"""Pydantic schemas for Soft POS endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel


class SoftPosInitiateRequest(BaseModel):
    amount_kobo: int
    transaction_ref: str


class SoftPosInitiateResponse(BaseModel):
    transaction_ref: str
    checkout_url: str
    amount_kobo: int
    amount_naira: float
    expires_at: str | None = None


class SoftPosStatusResponse(BaseModel):
    transaction_ref: str
    status: str  # pending | success | failed
    amount_kobo: int
    amount_naira: float


class SoftPosMerchantRow(BaseModel):
    id: uuid.UUID
    transaction_ref: str
    amount_kobo: int
    amount_naira: float
    status: str
    created_at: datetime

    model_config = {"from_attributes": True}


class SoftPosListResponse(BaseModel):
    items: list[SoftPosMerchantRow]
    total: int
    page: int
    per_page: int


class DeviceRegisterResponse(BaseModel):
    terminal_id: str
    merchant_id: str
