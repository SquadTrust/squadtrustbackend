"""Loan Pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class LoanEligibilityResponse(BaseModel):
    trust_score: int
    eligible: bool
    max_amount_naira: int
    interest_rate_monthly: float = 2.5
    recommended_tenor_days: int
    explanation: str


class LoanApplyRequest(BaseModel):
    amount_naira: int = Field(..., gt=0)
    tenor_days: int = Field(..., ge=30, le=90)


class LoanApplyResponse(BaseModel):
    loan_id: uuid.UUID
    status: str
    amount_naira: int
    tenor_days: int
    message: str


class LoanRow(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    merchant_id: uuid.UUID
    amount_naira: int
    tenor_days: int
    status: str
    approved_at: Optional[datetime]
    disbursed_at: Optional[datetime]
    created_at: datetime
