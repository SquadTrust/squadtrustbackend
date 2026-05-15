"""Merchants router.

Endpoints:
  POST /merchants                   — create a merchant
  GET  /merchants/{id}              — get merchant details
  GET  /merchants/{id}/trust-score  — (delegated to trust router)
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.merchant import Merchant
from app.schemas.merchant import MerchantCreate, MerchantRead

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/merchants", tags=["merchants"])


@router.post("", response_model=MerchantRead, status_code=201)
async def create_merchant(
    body: MerchantCreate,
    db: AsyncSession = Depends(get_db),
) -> MerchantRead:
    """Register a new merchant."""
    existing = await db.execute(select(Merchant).where(Merchant.email == body.email))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Merchant with this email already exists")

    merchant = Merchant(
        business_name=body.business_name,
        phone=body.phone,
        email=body.email,
        bvn=body.bvn,
        gtbank_account=body.gtbank_account,
    )
    db.add(merchant)
    await db.flush()

    return MerchantRead.model_validate(merchant)


@router.get("/by-phone/{phone}", response_model=MerchantRead)
async def get_merchant_by_phone(
    phone: str,
    db: AsyncSession = Depends(get_db),
) -> MerchantRead:
    """Look up a merchant by phone number (used by web and mobile login flows)."""
    result = await db.execute(select(Merchant).where(Merchant.phone == phone))
    merchant = result.scalar_one_or_none()
    if not merchant:
        raise HTTPException(status_code=404, detail="Merchant not found")
    return MerchantRead.model_validate(merchant)


@router.get("/{merchant_id}", response_model=MerchantRead)
async def get_merchant(
    merchant_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> MerchantRead:
    """Get merchant profile by ID."""
    result = await db.execute(select(Merchant).where(Merchant.id == merchant_id))
    merchant = result.scalar_one_or_none()
    if not merchant:
        raise HTTPException(status_code=404, detail="Merchant not found")
    return MerchantRead.model_validate(merchant)
