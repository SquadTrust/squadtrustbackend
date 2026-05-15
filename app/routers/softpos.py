"""Soft POS router.

Endpoints:
  POST /softpos/initiate          — merchant's phone creates a Squad payment, returns checkout_url
  GET  /softpos/status/{ref}      — mobile polls every 3s; proxies Squad verify if still pending
  GET  /softpos                   — merchant lists their soft POS transactions

Auth: accepts X-Merchant-Id (UUID) OR X-Merchant-Phone (phone number).
      Status endpoint is public (no auth) — anyone with the ref can poll.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db
from app.models.merchant import Merchant
from app.models.softpos_transaction import SoftPosStatus, SoftPosTransaction
from app.schemas.softpos import (
    DeviceRegisterResponse,
    SoftPosInitiateRequest,
    SoftPosInitiateResponse,
    SoftPosListResponse,
    SoftPosMerchantRow,
    SoftPosStatusResponse,
)
from app.services.trust_score import compute_trust_score
from app.squad.client import SquadClient
from app.squad.exceptions import SquadAPIError

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/softpos", tags=["softpos"])


async def _resolve_merchant(
    db: AsyncSession,
    x_merchant_id: str | None,
    x_merchant_phone: str | None,
) -> Merchant:
    """Resolve merchant from UUID header or phone header."""
    if x_merchant_id:
        try:
            uid = uuid.UUID(x_merchant_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid X-Merchant-Id header")
        result = await db.execute(select(Merchant).where(Merchant.id == uid))
    elif x_merchant_phone:
        result = await db.execute(
            select(Merchant).where(Merchant.phone == x_merchant_phone)
        )
    else:
        raise HTTPException(
            status_code=401,
            detail="Either X-Merchant-Id (UUID) or X-Merchant-Phone header is required",
        )

    merchant = result.scalar_one_or_none()
    if not merchant:
        raise HTTPException(status_code=404, detail="Merchant not found")
    return merchant


# ── POST /softpos/initiate ─────────────────────────────────────────────────────


@router.post("/initiate", response_model=SoftPosInitiateResponse, status_code=201)
async def initiate_softpos(
    body: SoftPosInitiateRequest,
    db: AsyncSession = Depends(get_db),
    x_merchant_id: str | None = Header(None),
    x_merchant_phone: str | None = Header(None),
) -> SoftPosInitiateResponse:
    """Merchant's phone initiates a Soft POS payment.

    Calls Squad's payment gateway to get a checkout URL, persists the
    transaction, and returns the URL for QR code display.

    Idempotent: if the ref already exists and is pending, returns a
    reconstructed response so the mobile can retry on reconnect.
    """
    merchant = await _resolve_merchant(db, x_merchant_id, x_merchant_phone)

    if body.amount_kobo <= 0:
        raise HTTPException(status_code=400, detail="amount_kobo must be positive")

    # Idempotency: existing pending ref → return reconstructed response
    existing_result = await db.execute(
        select(SoftPosTransaction).where(
            SoftPosTransaction.transaction_ref == body.transaction_ref,
            SoftPosTransaction.merchant_id == merchant.id,
        )
    )
    existing = existing_result.scalar_one_or_none()
    if existing:
        if existing.status == SoftPosStatus.pending:
            checkout_url = (
                f"{settings.FRONTEND_URL}/softpos/{body.transaction_ref}"
                f"?amount={body.amount_kobo}"
            )
            return SoftPosInitiateResponse(
                transaction_ref=existing.transaction_ref,
                checkout_url=checkout_url,
                amount_kobo=existing.amount_kobo,
                amount_naira=existing.amount_kobo / 100,
            )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Transaction {body.transaction_ref!r} already completed "
                f"with status '{existing.status.value}'. Use a new transaction_ref."
            ),
        )

    # Call Squad: initiate payment gateway transaction
    squad = SquadClient()
    checkout_url: str = ""

    try:
        pay_response = await squad.initiate_payment(
            email=f"{merchant.id}@squadtrust.io",
            amount_kobo=body.amount_kobo,
            transaction_ref=body.transaction_ref,
            callback_url=f"{settings.FRONTEND_URL}/softpos/callback",
            customer_name=merchant.business_name,
        )
        pay_data = pay_response.get("data", pay_response)
        checkout_url = (
            pay_data.get("checkout_url")
            or pay_data.get("payment_url")
            or pay_data.get("url")
            or ""
        )
    except SquadAPIError as exc:
        logger.error(
            "Squad payment initiation failed for softpos %s (status %s): %s",
            body.transaction_ref,
            exc.status_code,
            exc,
        )
        raise HTTPException(
            status_code=502,
            detail=f"Could not initiate payment: {exc}",
        ) from exc

    if not checkout_url:
        checkout_url = (
            f"{settings.FRONTEND_URL}/softpos/{body.transaction_ref}"
            f"?amount={body.amount_kobo}"
        )

    # Persist transaction
    tx = SoftPosTransaction(
        merchant_id=merchant.id,
        transaction_ref=body.transaction_ref,
        amount_kobo=body.amount_kobo,
        status=SoftPosStatus.pending,
    )
    db.add(tx)
    await db.flush()

    logger.info(
        "SoftPOS transaction %s created for %s (₦%.2f)",
        body.transaction_ref,
        merchant.business_name,
        body.amount_kobo / 100,
    )

    return SoftPosInitiateResponse(
        transaction_ref=body.transaction_ref,
        checkout_url=checkout_url,
        amount_kobo=body.amount_kobo,
        amount_naira=body.amount_kobo / 100,
    )


# ── GET /softpos/status/{transaction_ref} ─────────────────────────────────────


@router.get("/status/{transaction_ref}", response_model=SoftPosStatusResponse)
async def get_softpos_status(
    transaction_ref: str,
    db: AsyncSession = Depends(get_db),
) -> SoftPosStatusResponse:
    """Poll payment status — called by mobile every 3 seconds.

    When still pending, proxies a verify call to Squad so status is always
    fresh without requiring webhook delivery (demo-safe, no ngrok needed).
    """
    result = await db.execute(
        select(SoftPosTransaction).where(
            SoftPosTransaction.transaction_ref == transaction_ref
        )
    )
    tx = result.scalar_one_or_none()
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found")

    if tx.status == SoftPosStatus.pending:
        try:
            squad = SquadClient()
            verify_resp = await squad.verify_payment(transaction_ref)
            squad_status = (
                verify_resp.get("data", {}).get("transaction_status", "")
                or verify_resp.get("transaction_status", "")
            ).upper()

            if squad_status in ("SUCCESS", "SUCCESSFUL"):
                tx.status = SoftPosStatus.success
                await db.flush()
                logger.info("SoftPOS %s confirmed SUCCESS via verify poll", transaction_ref)
            elif squad_status in ("FAILED", "EXPIRED", "ABANDONED"):
                tx.status = SoftPosStatus.failed
                await db.flush()
        except SquadAPIError as exc:
            # Squad returns non-2xx for unfunded/pending txns — keep pending
            logger.debug(
                "Squad verify for %s returned %s — keeping pending",
                transaction_ref,
                exc.status_code,
            )

    return SoftPosStatusResponse(
        transaction_ref=tx.transaction_ref,
        status=tx.status.value,
        amount_kobo=tx.amount_kobo,
        amount_naira=tx.amount_kobo / 100,
    )


# ── GET /softpos — merchant list ───────────────────────────────────────────────


@router.get("", response_model=SoftPosListResponse)
async def list_softpos(
    page: int = 1,
    per_page: int = 20,
    date_from: date | None = Query(None, description="Filter from this date (YYYY-MM-DD, inclusive)"),
    db: AsyncSession = Depends(get_db),
    x_merchant_id: str | None = Header(None),
    x_merchant_phone: str | None = Header(None),
) -> SoftPosListResponse:
    """List soft POS transactions for this merchant (newest first).

    Optional `date_from` filters to transactions created on or after that date —
    pass today's date to get today's sales summary.
    """
    merchant = await _resolve_merchant(db, x_merchant_id, x_merchant_phone)
    offset = (page - 1) * per_page

    base_filter = [SoftPosTransaction.merchant_id == merchant.id]
    if date_from:
        start_dt = datetime(date_from.year, date_from.month, date_from.day, tzinfo=timezone.utc)
        base_filter.append(SoftPosTransaction.created_at >= start_dt)

    count_result = await db.execute(
        select(func.count(SoftPosTransaction.id)).where(*base_filter)
    )
    total = count_result.scalar_one() or 0

    rows_result = await db.execute(
        select(SoftPosTransaction)
        .where(*base_filter)
        .order_by(SoftPosTransaction.created_at.desc())
        .offset(offset)
        .limit(per_page)
    )
    rows = rows_result.scalars().all()

    items = [
        SoftPosMerchantRow(
            id=r.id,
            transaction_ref=r.transaction_ref,
            amount_kobo=r.amount_kobo,
            amount_naira=r.amount_kobo / 100,
            status=r.status.value,
            created_at=r.created_at,
        )
        for r in rows
    ]

    return SoftPosListResponse(items=items, total=total, page=page, per_page=per_page)


# ── POST /softpos/register-device ─────────────────────────────────────────────


@router.post("/register-device", response_model=DeviceRegisterResponse, status_code=200)
async def register_device(
    db: AsyncSession = Depends(get_db),
    x_merchant_id: str | None = Header(None),
    x_merchant_phone: str | None = Header(None),
) -> DeviceRegisterResponse:
    """Register the merchant's phone as a Soft POS terminal.

    Returns a deterministic terminal_id derived from the merchant UUID.
    The mobile stores this and passes it with subsequent payments.
    Calling multiple times for the same merchant always returns the same ID.
    """
    merchant = await _resolve_merchant(db, x_merchant_id, x_merchant_phone)
    terminal_id = f"term_{merchant.id.hex[:16]}"
    return DeviceRegisterResponse(
        terminal_id=terminal_id,
        merchant_id=str(merchant.id),
    )


# ── Internal helpers ───────────────────────────────────────────────────────────


async def _background_recompute_trust(merchant_id: uuid.UUID) -> None:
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
