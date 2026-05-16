"""Escrow Pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


class EscrowCreate(BaseModel):
    customer_phone: str = Field(..., min_length=10, max_length=20)
    customer_name: str = Field(..., min_length=1, max_length=255)
    amount_naira: float = Field(..., gt=0)
    product_description: str = Field(..., min_length=1)
    delivery_method: str = Field(
        ..., pattern="^(dispatch|pickup|courier)$"
    )


class EscrowCreateResponse(BaseModel):
    transaction_ref: str
    virtual_account_number: Optional[str]
    payment_url: str
    amount_kobo: int
    amount_naira: float
    expires_at: Optional[str]


class EscrowPublicView(BaseModel):
    model_config = {"from_attributes": True}

    transaction_ref: str
    merchant_business_name: str
    amount_naira: float
    product_description: Optional[str]
    virtual_account_number: Optional[str]
    bank_name: str = "Squad/GTBank"
    status: str
    created_at: datetime


class EscrowMerchantRow(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    transaction_ref: str
    amount_kobo: int
    amount_naira: float
    status: str
    product_description: Optional[str]
    delivery_method: Optional[str]
    virtual_account_number: Optional[str]
    created_at: datetime
    released_at: Optional[datetime]


class EscrowListResponse(BaseModel):
    items: list[EscrowMerchantRow]
    total: int
    page: int
    per_page: int


class VerifyNowResponse(BaseModel):
    verdict: str
    confidence: float
    reasoning: str
    red_flags: list[str]
    signals_used: dict
    buyer_sentiment_score: float


class ChatMessageCreate(BaseModel):
    sender: Literal["buyer", "merchant"]
    message: str = Field(..., min_length=1, max_length=2000)
    is_voice: bool = False


class ChatMessageOut(BaseModel):
    id: uuid.UUID
    sender: str
    message: str
    is_voice: bool
    sentiment_score: Optional[float] = None
    created_at: datetime


class ChatHistoryResponse(BaseModel):
    messages: list[ChatMessageOut]
    total: int
