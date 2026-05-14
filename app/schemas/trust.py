"""Trust Score Pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel


class TrustScoreResponse(BaseModel):
    merchant_id: uuid.UUID
    total_score: int
    rank: str
    loan_eligibility_naira: int
    components: dict
    explanation: str
    computed_at: datetime


class TrustScoreHistoryRow(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    score: int
    components: dict
    calculated_at: datetime


class RecomputeAllResponse(BaseModel):
    recomputed: int
    errors: int
    message: str
