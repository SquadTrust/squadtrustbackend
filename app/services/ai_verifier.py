"""AI Delivery Verification Service.

This is the centerpiece of SquadTrust's AI Automation pillar.
It uses Claude Sonnet to analyse logistics data + buyer-merchant chat logs
and decide whether to release escrowed funds.

Trigger points:
  1. Automatically when an escrow moves to "funded" AND has 2+ chat messages
     AND is older than 1 hour (called from webhook handler as background task).
  2. Manually via POST /escrow/{ref}/verify-now (demo trigger).

Decision outcomes:
  - approve_release + confidence > 0.75  → auto-release funds via Transfer API
  - reject_release  + confidence > 0.75  → mark refund_pending (VA auto-refunds)
  - anything else                        → needs_review (merchant can confirm manually)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone

import anthropic
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.models.ai_verification import AIVerification
from app.models.chat_log import ChatLog, ChatSender
from app.models.escrow_transaction import EscrowStatus, EscrowTransaction
from app.models.merchant import Merchant
from app.services.prompts.delivery_verification import (
    DELIVERY_VERIFICATION_SYSTEM,
    DELIVERY_VERIFICATION_TEMPLATE,
)
from app.squad.client import SquadClient
from app.squad.exceptions import SquadAPIError

logger = logging.getLogger(__name__)
settings = get_settings()

# ── Pydantic result model ──────────────────────────────────────────────────────


class VerificationResult(BaseModel):
    verdict: str  # approve_release | reject_release | needs_human_review
    confidence: float
    reasoning: str
    red_flags: list[str]
    signals_used: dict
    buyer_sentiment_score: float = 0.0


# ── Logistics Simulator ────────────────────────────────────────────────────────


class LogisticsSimulator:
    """Deterministic mock 3PL. Same escrow_transaction_id always → same result.

    In production this would call Sendbox / Kwik / GIG APIs.
    The hash-based selection ensures the demo is reproducible.
    """

    _OUTCOMES = [
        {
            "status": "delivered",
            "signed_by": "Buyer confirmed receipt",
            "timestamp": "2026-05-14T10:30:00Z",
            "provider": "Mock3PL",
        },
        {
            "status": "in_transit",
            "last_location": "Ojota Bus Stop, Lagos",
            "eta": "Within 2 hours",
            "provider": "Mock3PL",
        },
        {
            "status": "no_data",
            "provider": "Mock3PL",
            "note": "No tracking information available for this shipment",
        },
    ]

    @classmethod
    def get_status(cls, escrow_transaction_id: uuid.UUID) -> dict:
        """Pick a deterministic outcome based on the transaction ID hash."""
        idx = int(hashlib.md5(str(escrow_transaction_id).encode()).hexdigest(), 16) % len(
            cls._OUTCOMES
        )
        return cls._OUTCOMES[idx]


# ── Core verification function ─────────────────────────────────────────────────


async def verify_delivery(
    escrow_transaction_id: uuid.UUID,
    db: AsyncSession,
) -> VerificationResult:
    """Analyse a funded escrow transaction and decide whether to release funds.

    This function:
    1. Loads the escrow + merchant + chat logs from the DB.
    2. Gets logistics status from the simulator.
    3. Calls Claude Sonnet with a structured prompt.
    4. Parses the JSON verdict.
    5. Persists the result to ai_verifications.
    6. Takes action: auto-release, mark refund_pending, or needs_review.
    7. Returns the VerificationResult.

    Has an 8-second timeout. On timeout → needs_human_review (never blocks escrow).
    """
    try:
        return await asyncio.wait_for(
            _do_verify(escrow_transaction_id, db),
            timeout=8.0,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "AI verification timed out for escrow %s — defaulting to needs_human_review",
            escrow_transaction_id,
        )
        timeout_result = VerificationResult(
            verdict="needs_human_review",
            confidence=0.0,
            reasoning="AI verification timed out — manual review required.",
            red_flags=["ai_timeout"],
            signals_used={"timeout": True},
        )
        # Best-effort persist (don't fail if this also errors)
        try:
            await _persist_result(escrow_transaction_id, timeout_result, None, db)
            # Update escrow status
            await _apply_verdict(escrow_transaction_id, timeout_result, db)
        except Exception:
            logger.exception("Could not persist timeout result for escrow %s", escrow_transaction_id)
        return timeout_result


async def _do_verify(
    escrow_transaction_id: uuid.UUID,
    db: AsyncSession,
) -> VerificationResult:
    # 1. Load data ─────────────────────────────────────────────────────────────
    result = await db.execute(
        select(EscrowTransaction)
        .where(EscrowTransaction.id == escrow_transaction_id)
        .options(
            selectinload(EscrowTransaction.merchant),
            selectinload(EscrowTransaction.chat_logs),
        )
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise ValueError(f"Escrow transaction {escrow_transaction_id} not found")

    merchant: Merchant = escrow.merchant
    chat_logs: list[ChatLog] = sorted(
        escrow.chat_logs, key=lambda c: c.created_at, reverse=True
    )

    # 2. Calculate inputs ──────────────────────────────────────────────────────
    amount_naira = escrow.amount_kobo / 100
    hours_since_funded = 0.0
    if escrow.delivery_confirmed_at:
        delta = datetime.now(timezone.utc) - escrow.delivery_confirmed_at.replace(
            tzinfo=timezone.utc
        )
        hours_since_funded = delta.total_seconds() / 3600
    elif escrow.created_at:
        delta = datetime.now(timezone.utc) - escrow.created_at.replace(tzinfo=timezone.utc)
        hours_since_funded = delta.total_seconds() / 3600

    # 3. Logistics ─────────────────────────────────────────────────────────────
    logistics = LogisticsSimulator.get_status(escrow_transaction_id)

    # 4. Format chat log ───────────────────────────────────────────────────────
    if chat_logs:
        chat_lines = []
        for log in chat_logs:
            msg = log.message
            if msg.startswith("ENC:"):
                line = f"[{log.sender.value.upper()}] [E2E Encrypted — content unavailable for AI review]"
            elif msg.startswith("[ATT:") or "\n[ATT:" in msg:
                # Extract text before attachment tag
                text_part = msg.split("\n[ATT:")[0] if "\n[ATT:" in msg else ""
                # Get mime type from tag
                try:
                    att_tag = msg[msg.index("[ATT:"):msg.index("]")]
                    mime = att_tag.split(":")[1] if ":" in att_tag else "file"
                except Exception:
                    mime = "file"
                if text_part:
                    line = f"[{log.sender.value.upper()}] {text_part} [Attached: {mime}]"
                else:
                    line = f"[{log.sender.value.upper()}] [Attached: {mime}]"
            elif msg.startswith("[Voice] "):
                line = f"[{log.sender.value.upper()}] [Voice] {msg[8:]}"
            else:
                line = f"[{log.sender.value.upper()}] {msg}"
            chat_lines.append(line)
        chat_formatted = "\n".join(chat_lines)
    else:
        chat_formatted = "(No chat messages yet)"

    signals_used = {
        "amount_naira": amount_naira,
        "hours_since_funded": round(hours_since_funded, 2),
        "merchant_trust_score": merchant.trust_score,
        "logistics_status": logistics.get("status", "unknown"),
        "chat_message_count": len(chat_logs),
    }

    # 5. Build prompt ──────────────────────────────────────────────────────────
    user_message = DELIVERY_VERIFICATION_TEMPLATE.format(
        amount_naira=f"{amount_naira:,.2f}",
        hours_since_funded=f"{hours_since_funded:.1f}",
        merchant_trust_score=merchant.trust_score,
        logistics_json=json.dumps(logistics, indent=2),
        chat_log_formatted=chat_formatted,
    )

    # 6. Call Claude ───────────────────────────────────────────────────────────
    raw_llm_response: str | None = None
    parsed: dict = {}

    if settings.ANTHROPIC_API_KEY:
        client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
        message = await client.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=1024,
            system=DELIVERY_VERIFICATION_SYSTEM,
            messages=[{"role": "user", "content": user_message}],
        )
        raw_llm_response = message.content[0].text
        try:
            # Strip potential markdown code fences
            clean = raw_llm_response.strip()
            if clean.startswith("```"):
                clean = clean.split("```")[1]
                if clean.startswith("json"):
                    clean = clean[4:]
            parsed = json.loads(clean)
        except (json.JSONDecodeError, IndexError) as exc:
            logger.warning("Could not parse LLM JSON response: %s", exc)
            parsed = {}
    else:
        logger.warning(
            "ANTHROPIC_API_KEY not set — using rule-based fallback for escrow %s",
            escrow_transaction_id,
        )
        parsed = _rule_based_fallback(logistics, chat_logs, amount_naira)
        raw_llm_response = json.dumps(parsed)

    # 7. Build VerificationResult ───────────────────────────────────────────────
    verdict = parsed.get("verdict", "needs_human_review")
    confidence = float(parsed.get("confidence", 0.5))
    reasoning = parsed.get(
        "reasoning",
        "Verdict determined by rule-based fallback (LLM unavailable).",
    )
    red_flags = parsed.get("red_flags", [])
    buyer_sentiment = float(parsed.get("buyer_sentiment_score", 0.0))

    result_obj = VerificationResult(
        verdict=verdict,
        confidence=confidence,
        reasoning=reasoning,
        red_flags=red_flags,
        signals_used=signals_used,
        buyer_sentiment_score=buyer_sentiment,
    )

    # 8. Persist ───────────────────────────────────────────────────────────────
    await _persist_result(escrow_transaction_id, result_obj, raw_llm_response, db)

    # 9. Update sentiment scores on chat_logs ──────────────────────────────────
    for chat_log in chat_logs:
        if chat_log.sender == ChatSender.buyer:
            chat_log.sentiment_score = buyer_sentiment
    await db.flush()

    # 10. Apply verdict action ─────────────────────────────────────────────────
    await _apply_verdict(escrow_transaction_id, result_obj, db)

    logger.info(
        "AI verification complete for escrow %s: verdict=%s confidence=%.2f",
        escrow_transaction_id,
        verdict,
        confidence,
    )
    return result_obj


async def _persist_result(
    escrow_transaction_id: uuid.UUID,
    result: VerificationResult,
    raw_llm_response: str | None,
    db: AsyncSession,
) -> None:
    """Save the AIVerification record to the database."""
    verification = AIVerification(
        escrow_transaction_id=escrow_transaction_id,
        verdict=result.verdict,
        confidence=result.confidence,
        reasoning=result.reasoning,
        red_flags=result.red_flags,
        signals_used=result.signals_used,
        raw_llm_response=raw_llm_response,
    )
    db.add(verification)
    await db.flush()


async def _apply_verdict(
    escrow_transaction_id: uuid.UUID,
    result: VerificationResult,
    db: AsyncSession,
) -> None:
    """Take action on the escrow transaction based on the AI verdict.

    - approve_release + confidence > 0.75  → auto-transfer funds, mark released
    - reject_release  + confidence > 0.75  → mark refund_pending
    - anything else                        → mark needs_review
    """
    res = await db.execute(
        select(EscrowTransaction)
        .where(EscrowTransaction.id == escrow_transaction_id)
        .options(selectinload(EscrowTransaction.merchant))
    )
    escrow: EscrowTransaction | None = res.scalar_one_or_none()
    if not escrow or escrow.status not in (
        EscrowStatus.funded,
        EscrowStatus.ai_verifying,
        EscrowStatus.needs_review,
    ):
        return

    merchant: Merchant = escrow.merchant

    if result.verdict == "approve_release" and result.confidence > 0.75:
        # Auto-release: lookup account then transfer
        if merchant.gtbank_account:
            try:
                squad = SquadClient()
                lookup = await squad.lookup_account(
                    bank_code="000013",  # GTBank 6-digit code
                    account_number=merchant.gtbank_account,
                )
                account_name = (
                    lookup.get("data", {}).get("account_name", "")
                    or lookup.get("account_name", "")
                )
                transfer_ref = f"{settings.SQUAD_MERCHANT_ID}_ai_{uuid.uuid4().hex}"
                await squad.transfer(
                    transaction_ref=transfer_ref,
                    amount_kobo=escrow.amount_kobo,
                    bank_code="000013",
                    account_number=merchant.gtbank_account,
                    account_name=account_name,
                    remark=f"SquadTrust AI release for {escrow.transaction_ref}",
                )
                escrow.status = EscrowStatus.released
                escrow.released_by = "ai"
                escrow.released_at = datetime.now(timezone.utc)
                logger.info(
                    "AI auto-released escrow %s → merchant %s ₦%.2f",
                    escrow.transaction_ref,
                    merchant.business_name,
                    escrow.amount_kobo / 100,
                )
            except SquadAPIError as exc:
                logger.error(
                    "Squad transfer failed for AI release of %s: %s",
                    escrow.transaction_ref,
                    exc,
                )
                escrow.status = EscrowStatus.needs_review
        else:
            # No GTBank account configured — flag for manual review
            logger.warning(
                "Merchant %s has no gtbank_account; cannot auto-release escrow %s",
                merchant.id,
                escrow_transaction_id,
            )
            escrow.status = EscrowStatus.needs_review

    elif result.verdict == "reject_release" and result.confidence > 0.75:
        escrow.status = EscrowStatus.refund_pending
        escrow.refund_reason = result.reasoning
        logger.info(
            "AI rejected release for escrow %s — marked refund_pending",
            escrow.transaction_ref,
        )

    else:
        escrow.status = EscrowStatus.needs_review
        logger.info(
            "AI verdict ambiguous for escrow %s — marked needs_review",
            escrow.transaction_ref,
        )

    await db.flush()


# ── Rule-based fallback (when ANTHROPIC_API_KEY is not set) ───────────────────


def _rule_based_fallback(
    logistics: dict,
    chat_logs: list[ChatLog],
    amount_naira: float,
) -> dict:
    """Simple heuristic verdict when LLM is unavailable.

    Uses logistics status and keyword detection in chat messages.
    This is intentionally conservative.
    """
    logi_status = logistics.get("status", "no_data")
    # Filter out encrypted messages before keyword analysis
    readable_logs = [log for log in chat_logs if not log.message.startswith("ENC:")]
    chat_text = " ".join(log.message.lower() for log in readable_logs)

    DELIVERY_KEYWORDS = {"received", "delivered", "thanks", "thank you", "got it", "arrived"}
    DISPUTE_KEYWORDS = {"refund", "scam", "fraud", "wrong", "not delivered", "never arrived", "cancel"}

    has_delivery_signal = any(kw in chat_text for kw in DELIVERY_KEYWORDS)
    has_dispute_signal = any(kw in chat_text for kw in DISPUTE_KEYWORDS)
    red_flags = []

    if logi_status == "delivered" and has_delivery_signal and not has_dispute_signal:
        verdict = "approve_release"
        confidence = 0.82
        reasoning = (
            "Logistics confirms delivery and buyer messages indicate satisfaction. "
            "No dispute signals detected in chat."
        )
    elif has_dispute_signal:
        verdict = "reject_release"
        confidence = 0.80
        reasoning = "Buyer messages contain dispute or refund keywords."
        red_flags.append("buyer_dispute_keywords_detected")
    else:
        verdict = "needs_human_review"
        confidence = 0.50
        reasoning = (
            "Insufficient evidence to auto-decide. "
            f"Logistics: {logi_status}. Manual review recommended."
        )

    # Sentiment: naive
    sentiment = 0.5 if has_delivery_signal else (-0.5 if has_dispute_signal else 0.0)

    return {
        "verdict": verdict,
        "confidence": confidence,
        "reasoning": reasoning,
        "red_flags": red_flags,
        "buyer_sentiment_score": sentiment,
    }
