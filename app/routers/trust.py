"""Trust Score router.

Endpoints:
  GET  /merchants/{merchant_id}/trust-score   — latest score + components breakdown
  POST /admin/recompute-all-scores            — recompute for every merchant (nightly)
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.merchant import Merchant
from app.schemas.trust import RecomputeAllResponse, TrustScoreResponse
from app.services.trust_score import compute_trust_score

logger = logging.getLogger(__name__)

router = APIRouter(tags=["trust"])


@router.get(
    "/merchants/{merchant_id}/trust-score",
    response_model=TrustScoreResponse,
    summary="Get latest trust score for a merchant",
)
async def get_trust_score(
    merchant_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> TrustScoreResponse:
    """Compute (or recompute) the trust score for a merchant and return it with
    the full components breakdown.

    Note: This endpoint recomputes on each call to always reflect the latest data.
    The result is also persisted to trust_score_history.
    """
    result = await compute_trust_score(merchant_id, db)

    return TrustScoreResponse(
        merchant_id=merchant_id,
        total_score=result.total_score,
        rank=result.rank,
        loan_eligibility_naira=result.loan_eligibility_naira,
        components=result.components,
        explanation=result.explanation,
        computed_at=datetime.now(timezone.utc),
    )


@router.post(
    "/admin/recompute-all-scores",
    response_model=RecomputeAllResponse,
    summary="Recompute trust scores for all merchants",
    tags=["admin"],
)
async def recompute_all_scores(
    db: AsyncSession = Depends(get_db),
) -> RecomputeAllResponse:
    """Recompute trust scores for every merchant in the database.

    This is used as a nightly batch job (no cron daemon — just call this endpoint).
    Fine to run during demo rehearsal too.
    """
    result = await db.execute(select(Merchant.id))
    merchant_ids = [row[0] for row in result.fetchall()]

    recomputed = 0
    errors = 0

    for merchant_id in merchant_ids:
        try:
            await compute_trust_score(merchant_id, db)
            recomputed += 1
        except Exception as exc:
            logger.error("Failed to recompute score for merchant %s: %s", merchant_id, exc)
            errors += 1

    return RecomputeAllResponse(
        recomputed=recomputed,
        errors=errors,
        message=(
            f"Recomputed {recomputed} merchants successfully."
            + (f" {errors} errors — check logs." if errors else "")
        ),
    )
