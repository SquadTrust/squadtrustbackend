"""Webhooks router — receives Squad payment notifications.

Endpoints:
  POST /webhooks/squad/dynamic-va  — Squad Dynamic VA payment events
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db
from app.models.escrow_transaction import EscrowStatus, EscrowTransaction
from app.models.softpos_transaction import SoftPosStatus, SoftPosTransaction
from app.services.trust_score import compute_trust_score

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def _verify_squad_signature(payload: dict, signature: str | None, secret: str) -> bool:
    """Verify HMAC-SHA512 signature from x-squad-encrypted-body header.

    Per SQUAD_REFERENCE.md §6.6: the signed payload is:
      {"transaction_reference": "...", "amount_received": "...", "merchant_reference": "..."}
    """
    if not signature:
        return False
    try:
        body_to_sign = json.dumps(
            {
                "transaction_reference": payload.get("transaction_reference", ""),
                "amount_received": payload.get("amount_received", ""),
                "merchant_reference": payload.get("merchant_reference", ""),
            },
            separators=(",", ":"),
            sort_keys=True,
        )
        expected = hmac.new(
            secret.encode(),
            body_to_sign.encode(),
            hashlib.sha512,
        ).hexdigest()
        return hmac.compare_digest(expected.upper(), signature.upper())
    except Exception:
        return False


@router.post("/squad/dynamic-va", status_code=200)
async def squad_dynamic_va_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_squad_encrypted_body: str | None = Header(None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Receive Squad Dynamic VA payment events.

    Always returns HTTP 200 — Squad expects this even on errors.

    Events handled:
      SUCCESS  → escrow status = funded, trigger AI verification
      MISMATCH → escrow status = expired (Squad auto-refunds)
      EXPIRED  → escrow status = expired (Squad auto-refunds)
    """
    try:
        payload = await request.json()
    except Exception:
        logger.warning("Webhook received non-JSON payload")
        return {"status": "ignored", "reason": "invalid json"}

    logger.info("Squad Dynamic VA webhook received: %s", json.dumps(payload)[:300])

    # Signature verification (configurable strict mode)
    if settings.WEBHOOK_STRICT_MODE:
        valid = _verify_squad_signature(payload, x_squad_encrypted_body, settings.SQUAD_SECRET_KEY)
        if not valid:
            logger.warning("Webhook signature verification FAILED — rejecting (WEBHOOK_STRICT_MODE=true)")
            return {"status": "rejected", "reason": "invalid signature"}
    else:
        if x_squad_encrypted_body:
            valid = _verify_squad_signature(payload, x_squad_encrypted_body, settings.SQUAD_SECRET_KEY)
            if not valid:
                logger.warning(
                    "Webhook signature mismatch — processing anyway (WEBHOOK_STRICT_MODE=false)"
                )

    transaction_status = payload.get("transaction_status", "").upper()
    # Squad uses merchant_reference for the tx ref we set
    transaction_ref = (
        payload.get("merchant_reference")
        or payload.get("transaction_reference")
        or ""
    )

    if not transaction_ref:
        logger.warning("Webhook missing transaction_reference — ignoring")
        return {"status": "ignored", "reason": "missing transaction_reference"}

    # Find escrow row
    result = await db.execute(
        select(EscrowTransaction).where(
            EscrowTransaction.transaction_ref == transaction_ref
        )
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        logger.warning("Webhook ref %s not found in DB — ignoring", transaction_ref)
        return {"status": "ignored", "reason": "transaction_ref not found"}

    if transaction_status == "SUCCESS":
        if escrow.status == EscrowStatus.pending:
            escrow.status = EscrowStatus.funded
            await db.flush()
            logger.info("Escrow %s funded via Squad webhook", transaction_ref)

            # Trigger AI verification in background if conditions are met
            background_tasks.add_task(
                _maybe_trigger_ai_verification, escrow_id=escrow.id
            )
        else:
            logger.info(
                "Webhook SUCCESS for %s but status is already '%s' — skipping",
                transaction_ref,
                escrow.status.value,
            )

    elif transaction_status in ("MISMATCH", "EXPIRED"):
        if escrow.status in (EscrowStatus.pending, EscrowStatus.funded):
            escrow.status = EscrowStatus.expired
            await db.flush()
            logger.info("Escrow %s marked expired (%s)", transaction_ref, transaction_status)

    else:
        logger.info("Unhandled webhook event type: %s", transaction_status)

    return {"status": "ok"}


@router.post("/squad/softpos", status_code=200)
async def squad_softpos_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_squad_encrypted_body: str | None = Header(None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Receive Squad payment gateway events for Soft POS transactions.

    Always returns HTTP 200. Squad payment gateway webhook payload:
    {
        "transaction_status": "SUCCESS" | "FAILED",
        "transaction_reference": "spos_...",
        "amount": 10000,  # in kobo
        ...
    }
    """
    try:
        payload = await request.json()
    except Exception:
        logger.warning("SoftPOS webhook received non-JSON payload")
        return {"status": "ignored", "reason": "invalid json"}

    logger.info("Squad SoftPOS webhook received: %s", json.dumps(payload)[:300])

    # Signature verification (configurable strict mode)
    if settings.WEBHOOK_STRICT_MODE:
        valid = _verify_squad_signature(payload, x_squad_encrypted_body, settings.SQUAD_SECRET_KEY)
        if not valid:
            logger.warning(
                "SoftPOS webhook signature verification FAILED — rejecting (WEBHOOK_STRICT_MODE=true)"
            )
            return {"status": "rejected", "reason": "invalid signature"}
    else:
        if x_squad_encrypted_body:
            valid = _verify_squad_signature(payload, x_squad_encrypted_body, settings.SQUAD_SECRET_KEY)
            if not valid:
                logger.warning(
                    "SoftPOS webhook signature mismatch — processing anyway (WEBHOOK_STRICT_MODE=false)"
                )

    # Squad may nest payload under a "body" key in some event types
    body = payload.get("body", payload)
    transaction_status = (
        payload.get("transaction_status") or body.get("transaction_status") or ""
    ).upper()

    transaction_ref = (
        payload.get("transaction_reference")
        or payload.get("merchant_reference")
        or body.get("transaction_reference")
        or body.get("merchant_reference")
        or ""
    )

    if not transaction_ref:
        logger.warning("SoftPOS webhook missing transaction_reference — ignoring")
        return {"status": "ignored", "reason": "missing transaction_reference"}

    result = await db.execute(
        select(SoftPosTransaction).where(
            SoftPosTransaction.transaction_ref == transaction_ref
        )
    )
    tx = result.scalar_one_or_none()
    if not tx:
        logger.warning(
            "SoftPOS webhook ref %s not found in DB — ignoring", transaction_ref
        )
        return {"status": "ignored", "reason": "transaction_ref not found"}

    if transaction_status in ("SUCCESS", "SUCCESSFUL"):
        if tx.status == SoftPosStatus.pending:
            tx.status = SoftPosStatus.success
            await db.flush()
            logger.info("SoftPOS %s marked success via webhook", transaction_ref)
            background_tasks.add_task(_background_recompute_trust, tx.merchant_id)
        else:
            logger.info(
                "SoftPOS webhook SUCCESS for %s but status is already '%s' — skipping",
                transaction_ref,
                tx.status.value,
            )
    elif transaction_status in ("FAILED", "EXPIRED", "ABANDONED"):
        if tx.status == SoftPosStatus.pending:
            tx.status = SoftPosStatus.failed
            await db.flush()
            logger.info(
                "SoftPOS %s marked failed (%s) via webhook", transaction_ref, transaction_status
            )

    else:
        logger.info("SoftPOS webhook unhandled event type: %s", transaction_status)

    return {"status": "ok"}


async def _background_recompute_trust(merchant_id) -> None:
    """Fire-and-forget trust score recomputation after soft POS success."""
    from app.db import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        try:
            await compute_trust_score(merchant_id, session)
            await session.commit()
        except Exception as exc:
            logger.error(
                "Background trust recompute failed for merchant %s: %s", merchant_id, exc
            )


async def _maybe_trigger_ai_verification(escrow_id) -> None:
    """Background task: run AI verification when escrow is funded with enough evidence.

    Conditions:
    - Status must be funded
    - At least 2 chat messages
    - Escrow age > 1 hour

    Per Prompt 3.1 spec.
    """
    import uuid
    from datetime import datetime, timedelta, timezone

    from app.db import AsyncSessionLocal
    from app.models.chat_log import ChatLog
    from app.services.ai_verifier import verify_delivery

    async with AsyncSessionLocal() as session:
        try:
            result = await session.execute(
                select(EscrowTransaction).where(EscrowTransaction.id == escrow_id)
            )
            escrow = result.scalar_one_or_none()
            if not escrow or escrow.status != EscrowStatus.funded:
                return

            # Check age > 1 hour
            age_hours = (
                datetime.now(timezone.utc) - escrow.created_at.replace(tzinfo=timezone.utc)
            ).total_seconds() / 3600
            if age_hours < 1.0:
                logger.info(
                    "Escrow %s is only %.1fh old — skipping auto AI verification",
                    escrow.transaction_ref,
                    age_hours,
                )
                return

            # Check 2+ chat messages
            chat_count_result = await session.execute(
                select(ChatLog).where(ChatLog.escrow_transaction_id == escrow_id)
            )
            chat_count = len(chat_count_result.scalars().all())
            if chat_count < 2:
                logger.info(
                    "Escrow %s has only %d chat message(s) — skipping auto AI verification",
                    escrow.transaction_ref,
                    chat_count,
                )
                return

            # Mark ai_verifying while we work
            escrow.status = EscrowStatus.ai_verifying
            await session.flush()

            await verify_delivery(escrow_id, session)
            await session.commit()

        except Exception as exc:
            logger.error("Background AI verification failed for escrow %s: %s", escrow_id, exc)
