"""Trust Score Engine for SquadTrust.

This is a weighted heuristic engine — NOT a trained ML model.
It is intentionally interpretable and auditable.

Components (weights sum to 1.0):
  1. Fulfillment Rate   0.35  →  max 350 pts
  2. Velocity           0.20  →  max 200 pts
  3. Refund Rate        0.15  →  max 150 pts
  4. Soft POS Volume    0.15  →  max 150 pts
  5. Chat Sentiment     0.10  →  max 100 pts
  6. Account Age        0.05  →  max 50  pts
                                ─────────
  Total possible               1000 pts

Loan eligibility bands (unlocked by score):
  < 500     ₦0         not eligible
  500-699   ₦25,000
  700-849   ₦100,000
  850-949   ₦500,000
  950+      ₦2,000,000

Trust rank bands:
  < 200     "New"
  200-499   "Building Trust"
  500-749   "Trusted"
  750-899   "Trusted+"
  900+      "SquadTrust Elite"
"""

from __future__ import annotations

import logging
import math
import uuid
from datetime import datetime, timedelta, timezone

import anthropic
from pydantic import BaseModel
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.chat_log import ChatLog, ChatSender
from app.models.escrow_transaction import EscrowStatus, EscrowTransaction
from app.models.merchant import Merchant
from app.models.softpos_transaction import SoftPosStatus, SoftPosTransaction
from app.models.trust_score import TrustScoreHistory
from app.services.prompts.delivery_verification import TRUST_SCORE_EXPLANATION_TEMPLATE

logger = logging.getLogger(__name__)
settings = get_settings()

# ── Pydantic result model ──────────────────────────────────────────────────────


class TrustScoreResult(BaseModel):
    total_score: int
    components: dict
    rank: str
    loan_eligibility_naira: int
    explanation: str

    # Convenience
    @property
    def interest_rate_monthly(self) -> float:
        return 2.5

    @property
    def recommended_tenor_days(self) -> int:
        if self.total_score >= 850:
            return 90
        if self.total_score >= 700:
            return 60
        return 30


# ── Rank + Loan helpers ────────────────────────────────────────────────────────


def _score_to_rank(score: int) -> str:
    if score < 200:
        return "New"
    if score < 500:
        return "Building Trust"
    if score < 750:
        return "Trusted"
    if score < 900:
        return "Trusted+"
    return "SquadTrust Elite"


def _score_to_loan_ceiling(score: int) -> int:
    """Returns the maximum loan amount in Naira."""
    if score < 500:
        return 0
    if score < 700:
        return 25_000
    if score < 850:
        return 100_000
    if score < 950:
        return 500_000
    return 2_000_000


# ── Component calculators (pure functions for testability) ─────────────────────


def _fulfillment_points(released: int, total_completed: int) -> float:
    """Weight 0.35 → max 350 pts.

    released_transactions / total_completed_transactions × 350
    Only counts transactions older than 24 hours (enforced by caller).
    """
    if total_completed == 0:
        return 0.0
    rate = released / total_completed
    return min(350.0, rate * 350.0)


def _velocity_points(tx_count_30d: int) -> float:
    """Weight 0.20 → max 200 pts.
    Log-scaled so the first transactions matter most.
    0  → 0, 1 → 50, 10 → 130, 50+ → 200
    """
    if tx_count_30d <= 0:
        return 0.0
    if tx_count_30d >= 50:
        return 200.0
    if tx_count_30d <= 10:
        return 50.0 + (tx_count_30d - 1) * (130.0 - 50.0) / 9.0
    return 130.0 + (tx_count_30d - 10) * (200.0 - 130.0) / 40.0


def _refund_points(refunded: int, total: int) -> float:
    """Weight 0.15 → max 150 pts.

    0% refunds → 150 pts, 5% → 100 pts, 20%+ → 0 pts.
    Linear interpolation between breakpoints.
    """
    if total == 0:
        return 150.0  # Assumes tests handle 0 manually
    rate = refunded / total
    if rate <= 0.0:
        return 150.0
    if rate >= 0.20:
        return 0.0
    if rate <= 0.05:
        # Linear: 150 → 100 over 0→5%
        return 150.0 - (rate / 0.05) * 50.0
    # Linear: 100 → 0 over 5%→20%
    return 100.0 - ((rate - 0.05) / 0.15) * 100.0


def _softpos_points(total_naira_30d: float) -> float:
    """Weight 0.15 → max 150 pts.

    0 → 0, ₦100k → 75, ₦1m+ → 150 (log-scaled).
    """
    if total_naira_30d <= 0:
        return 0.0
    if total_naira_30d >= 1_000_000:
        return 150.0
    if total_naira_30d <= 100_000:
        return (total_naira_30d / 100_000.0) * 75.0
    ratio = math.log10(total_naira_30d) - 5.0
    return 75.0 + ratio * 75.0



def _sentiment_points(avg_sentiment: float) -> float:
    """Weight 0.10 → max 100 pts.

    Normalise from [-1, +1] to [0, 100].
    """
    return max(0.0, min(100.0, (avg_sentiment + 1.0) / 2.0 * 100.0))


def _age_points(account_days: int) -> float:
    """Weight 0.05 → max 50 pts.

    0 days → 0, 30 days → 25, 90+ days → 50.
    """
    if account_days <= 0:
        return 0.0
    if account_days >= 90:
        return 50.0
    if account_days <= 30:
        return (account_days / 30.0) * 25.0
    # Linear: 25 → 50 over 30→90 days
    return 25.0 + ((account_days - 30) / 60.0) * 25.0


# ── Main compute function ──────────────────────────────────────────────────────


async def compute_trust_score(
    merchant_id: uuid.UUID,
    db: AsyncSession,
) -> TrustScoreResult:
    """Compute and persist the trust score for a merchant.

    DB queries are all async. The result is written to trust_score_history
    and the merchants.trust_score column is updated.
    """
    now = datetime.now(timezone.utc)
    cutoff_24h = now - timedelta(hours=24)
    cutoff_30d = now - timedelta(days=30)

    # ── Load merchant ──────────────────────────────────────────────────────────
    merchant_result = await db.execute(
        select(Merchant).where(Merchant.id == merchant_id)
    )
    merchant = merchant_result.scalar_one_or_none()
    if not merchant:
        raise ValueError(f"Merchant {merchant_id} not found")

    # ── 1. Fulfillment Rate (only txns older than 24h) ─────────────────────────
    total_completed_result = await db.execute(
        select(func.count(EscrowTransaction.id)).where(
            and_(
                EscrowTransaction.merchant_id == merchant_id,
                EscrowTransaction.status.in_(
                    [EscrowStatus.released, EscrowStatus.refunded]
                ),
                EscrowTransaction.created_at < cutoff_24h,
            )
        )
    )
    total_completed = total_completed_result.scalar_one() or 0

    released_result = await db.execute(
        select(func.count(EscrowTransaction.id)).where(
            and_(
                EscrowTransaction.merchant_id == merchant_id,
                EscrowTransaction.status == EscrowStatus.released,
                EscrowTransaction.created_at < cutoff_24h,
            )
        )
    )
    released = released_result.scalar_one() or 0

    fulfillment_pct = released / total_completed if total_completed > 0 else 0.0
    fulfillment_pts = _fulfillment_points(released, total_completed)

    # ── 2. Transaction Velocity (last 30 days) ─────────────────────────────────
    velocity_result = await db.execute(
        select(func.count(EscrowTransaction.id)).where(
            and_(
                EscrowTransaction.merchant_id == merchant_id,
                EscrowTransaction.created_at >= cutoff_30d,
            )
        )
    )
    tx_count_30d = velocity_result.scalar_one() or 0
    velocity_pts = _velocity_points(tx_count_30d)

    # ── 3. Refund Rate (all time) ──────────────────────────────────────────────
    total_all_result = await db.execute(
        select(func.count(EscrowTransaction.id)).where(
            EscrowTransaction.merchant_id == merchant_id,
        )
    )
    total_all = total_all_result.scalar_one() or 0

    refunded_result = await db.execute(
        select(func.count(EscrowTransaction.id)).where(
            and_(
                EscrowTransaction.merchant_id == merchant_id,
                EscrowTransaction.status == EscrowStatus.refunded,
            )
        )
    )
    refunded = refunded_result.scalar_one() or 0
    refund_pct = refunded / total_all if total_all > 0 else 0.0
    refund_pts = _refund_points(refunded, total_all)

    # ── 4. Soft POS Volume (last 30 days) ─────────────────────────────────────
    softpos_result = await db.execute(
        select(func.coalesce(func.sum(SoftPosTransaction.amount_kobo), 0)).where(
            and_(
                SoftPosTransaction.merchant_id == merchant_id,
                SoftPosTransaction.status == SoftPosStatus.success,
                SoftPosTransaction.created_at >= cutoff_30d,
            )
        )
    )
    softpos_kobo_30d = softpos_result.scalar_one() or 0
    softpos_naira_30d = float(softpos_kobo_30d) / 100
    softpos_pts = _softpos_points(softpos_naira_30d)

    # ── 5. Chat Sentiment (last 20 buyer messages across all escrows) ──────────
    sentiment_result = await db.execute(
        select(ChatLog.sentiment_score).where(
            and_(
                ChatLog.escrow_transaction_id == EscrowTransaction.id,
                EscrowTransaction.merchant_id == merchant_id,
                ChatLog.sender == ChatSender.buyer,
                ChatLog.sentiment_score.isnot(None),
            )
        ).order_by(ChatLog.created_at.desc()).limit(20)
    )
    sentiment_scores = [row[0] for row in sentiment_result.fetchall() if row[0] is not None]
    avg_sentiment = sum(sentiment_scores) / len(sentiment_scores) if sentiment_scores else 0.0
    sentiment_pts = _sentiment_points(avg_sentiment)

    # ── 6. Account Age ────────────────────────────────────────────────────────
    account_days = (now - merchant.created_at.replace(tzinfo=timezone.utc)).days
    age_pts = _age_points(account_days)

    # ── Total Score ───────────────────────────────────────────────────────────
    if total_completed == 0 and total_all == 0 and softpos_kobo_30d == 0:
        total_score = 0
    else:
        total_score = int(
            fulfillment_pts + velocity_pts + refund_pts + softpos_pts + sentiment_pts + age_pts
        )
        total_score = max(0, min(1000, total_score))

    rank = _score_to_rank(total_score)
    loan_ceiling = _score_to_loan_ceiling(total_score)

    components = {
        "fulfillment_rate": {
            "points": round(fulfillment_pts, 1),
            "max": 350,
            "fulfillment_pct": round(fulfillment_pct, 4),
            "released": released,
            "total_completed": total_completed,
        },
        "velocity": {
            "points": round(velocity_pts, 1),
            "max": 200,
            "tx_count_30d": tx_count_30d,
        },
        "refund_rate": {
            "points": round(refund_pts, 1),
            "max": 150,
            "refund_pct": round(refund_pct, 4),
            "refunded": refunded,
            "total": total_all,
        },
        "softpos_volume": {
            "points": round(softpos_pts, 1),
            "max": 150,
            "softpos_naira_30d": round(softpos_naira_30d, 2),
        },
        "chat_sentiment": {
            "points": round(sentiment_pts, 1),
            "max": 100,
            "avg_sentiment": round(avg_sentiment, 3),
            "sample_count": len(sentiment_scores),
        },
        "account_age": {
            "points": round(age_pts, 1),
            "max": 50,
            "account_days": account_days,
        },
    }

    # ── LLM explanation ───────────────────────────────────────────────────────
    explanation = await _generate_explanation(
        merchant_name=merchant.business_name.split()[0],
        total_score=total_score,
        rank=rank,
        loan_ceiling=loan_ceiling,
        components=components,
        fulfillment_pct=fulfillment_pct,
        tx_count=tx_count_30d,
        refund_pct=refund_pct,
        softpos_naira=softpos_naira_30d,
        avg_sentiment=avg_sentiment,
        account_days=account_days,
    )

    # ── Persist to trust_score_history ────────────────────────────────────────
    history_entry = TrustScoreHistory(
        merchant_id=merchant_id,
        score=total_score,
        components=components,
    )
    db.add(history_entry)

    # Update the denormalised trust_score on the merchant row
    merchant.trust_score = total_score
    await db.flush()

    logger.info(
        "Trust score computed for merchant %s: %d (%s) — loan ceiling ₦%s",
        merchant_id,
        total_score,
        rank,
        f"{loan_ceiling:,}",
    )

    return TrustScoreResult(
        total_score=total_score,
        components=components,
        rank=rank,
        loan_eligibility_naira=loan_ceiling,
        explanation=explanation,
    )


async def _generate_explanation(
    merchant_name: str,
    total_score: int,
    rank: str,
    loan_ceiling: int,
    components: dict,
    fulfillment_pct: float,
    tx_count: int,
    refund_pct: float,
    softpos_naira: float,
    avg_sentiment: float,
    account_days: int,
) -> str:
    """Ask Claude to generate a plain-English score explanation in Lagos-trader tone."""
    if not settings.ANTHROPIC_API_KEY:
        return _fallback_explanation(
            merchant_name, total_score, rank, loan_ceiling, fulfillment_pct, refund_pct
        )

    prompt = TRUST_SCORE_EXPLANATION_TEMPLATE.format(
        merchant_name=merchant_name,
        total_score=total_score,
        rank=rank,
        fulfillment_points=components["fulfillment_rate"]["points"],
        fulfillment_pct=fulfillment_pct,
        velocity_points=components["velocity"]["points"],
        tx_count=tx_count,
        refund_points=components["refund_rate"]["points"],
        refund_pct=refund_pct,
        softpos_points=components["softpos_volume"]["points"],
        softpos_naira=softpos_naira,
        sentiment_points=components["chat_sentiment"]["points"],
        age_points=components["account_age"]["points"],
        account_days=account_days,
        loan_ceiling=loan_ceiling,
    )

    try:
        client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
        message = await client.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=256,
            messages=[{"role": "user", "content": prompt}],
        )
        return message.content[0].text.strip()
    except Exception as exc:
        logger.warning("LLM explanation failed: %s — using fallback", exc)
        return _fallback_explanation(
            merchant_name, total_score, rank, loan_ceiling, fulfillment_pct, refund_pct
        )


def _fallback_explanation(
    merchant_name: str,
    total_score: int,
    rank: str,
    loan_ceiling: int,
    fulfillment_pct: float,
    refund_pct: float,
) -> str:
    """Rule-based explanation when LLM is unavailable."""
    first_name = merchant_name.split()[0]
    if total_score == 0:
        return (
            f"{first_name}, you're just getting started on SquadTrust — "
            "make your first sale to begin building your trust score. "
            "Complete your first escrow transaction to unlock your merchant profile."
        )
    if refund_pct > 0.10:
        return (
            f"{first_name}, your score of {total_score}/1000 puts you in the '{rank}' tier. "
            f"Your refund rate ({refund_pct:.0%}) is dragging your score down — "
            "focus on reducing refunds to unlock higher loan tiers."
        )
    if fulfillment_pct >= 0.90 and loan_ceiling > 0:
        return (
            f"{first_name}, your {fulfillment_pct:.0%} fulfillment rate is excellent — "
            f"that's what puts you at {total_score}/1000 ('{rank}'). "
            f"You're eligible for up to ₦{loan_ceiling:,} working capital."
        )
    return (
        f"{first_name}, your trust score is {total_score}/1000 ('{rank}'). "
        "Keep completing orders on time and using NFC payments to grow your score "
        f"and unlock up to ₦{loan_ceiling:,} in working capital."
    )
