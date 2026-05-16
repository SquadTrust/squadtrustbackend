"""Escrow Pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator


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
    released_by: Optional[str] = None
    refund_reason: Optional[str] = None
    ai_verdict: Optional[str] = None
    ai_confidence: Optional[float] = None
    ai_reasoning: Optional[str] = None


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
    released_by: Optional[str] = None
    refund_reason: Optional[str] = None
    ai_verdict: Optional[str] = None
    ai_confidence: Optional[float] = None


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
    message: str = Field(default="", max_length=4000)
    is_voice: bool = False
    attachment_data: Optional[str] = Field(None, description="base64 data URL e.g. data:image/jpeg;base64,...")
    attachment_filename: Optional[str] = Field(None, max_length=255)

    @model_validator(mode='after')
    def require_message_or_attachment(self) -> 'ChatMessageCreate':
        if not self.message.strip() and not self.attachment_data:
            raise ValueError("Either message or attachment_data is required")
        return self


class ChatMessageOut(BaseModel):
    id: uuid.UUID
    sender: str
    message: str
    is_voice: bool
    sentiment_score: Optional[float] = None
    created_at: datetime
    is_encrypted: bool = False
    has_attachment: bool = False
    attachment_filename: Optional[str] = None
    attachment_data: Optional[str] = None


class ChatHistoryResponse(BaseModel):
    messages: list[ChatMessageOut]
    total: int
