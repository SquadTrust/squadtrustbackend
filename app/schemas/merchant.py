"""Merchant Pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class MerchantCreate(BaseModel):
    business_name: str = Field(..., min_length=1, max_length=255)
    phone: str = Field(..., min_length=10, max_length=20)
    email: EmailStr
    password: str = Field(..., min_length=6, max_length=128)
    bvn: str | None = Field(None, min_length=11, max_length=11)
    gtbank_account: str | None = Field(None, min_length=10, max_length=10)


class MerchantLogin(BaseModel):
    phone: str = Field(..., min_length=10, max_length=20)
    password: str = Field(..., min_length=1, max_length=128)


class MerchantRead(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    business_name: str
    phone: str
    email: str
    trust_score: int
    created_at: datetime
