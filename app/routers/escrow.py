"""Escrow router.

Endpoints:
  POST /escrow/create                    — merchant creates an escrow link
  GET  /escrow/{transaction_ref}         — buyer views payment page data
  GET  /escrow                           — merchant lists their escrow transactions
  POST /escrow/{transaction_ref}/confirm-delivery  — merchant manually confirms
  POST /escrow/{transaction_ref}/verify-now        — trigger AI verification (demo)
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.db import get_db
from app.models.customer import Customer
from app.models.escrow_transaction import EscrowStatus, EscrowTransaction
from app.models.merchant import Merchant
from app.schemas.escrow import (
    EscrowCreate,
    EscrowCreateResponse,
    EscrowListResponse,
    EscrowMerchantRow,
    EscrowPublicView,
    VerifyNowResponse,
)
from app.services.trust_score import compute_trust_score
from app.squad.client import SquadClient
from app.squad.exceptions import SquadAPIError

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/escrow", tags=["escrow"])


def _get_merchant_id(x_merchant_id: str = Header(...)) -> uuid.UUID:
    try:
        return uuid.UUID(x_merchant_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid X-Merchant-Id header")


# ── POST /escrow/create ────────────────────────────────────────────────────────


@router.post("/create", response_model=EscrowCreateResponse, status_code=201)
async def create_escrow(
    body: EscrowCreate,
    merchant_id: uuid.UUID = Depends(_get_merchant_id),
    db: AsyncSession = Depends(get_db),
) -> EscrowCreateResponse:
    """Create an escrow transaction and assign a Squad Dynamic VA to the buyer."""

    # Verify merchant exists
    merchant_result = await db.execute(select(Merchant).where(Merchant.id == merchant_id))
    merchant = merchant_result.scalar_one_or_none()
    if not merchant:
        raise HTTPException(status_code=404, detail="Merchant not found")

    # Generate tx ref
    transaction_ref = f"esc_{uuid.uuid4().hex}"
    amount_kobo = int(body.amount_naira * 100)

    # Find or create customer
    cust_result = await db.execute(
        select(Customer).where(Customer.phone == body.customer_phone)
    )
    customer = cust_result.scalar_one_or_none()
    if not customer:
        customer = Customer(
            phone=body.customer_phone,
            name=body.customer_name,
        )
        db.add(customer)
        await db.flush()

    # Call Squad: assign a Dynamic VA
    squad = SquadClient()
    va_data: dict = {}
    virtual_account_number: str | None = None

    try:
        # Use customer phone as the "email" field since VA requires email
        va_response = await squad.initiate_dynamic_va(
            transaction_ref=transaction_ref,
            amount_kobo=amount_kobo,
            duration_seconds=86400,  # 24 hours
            email=f"{body.customer_phone}@squadtrust.io",
        )
        va_data = va_response.get("data", va_response)
        virtual_account_number = (
            va_data.get("virtual_account_number")
            or va_data.get("virtualAccountNumber")
            or va_data.get("account_number")
        )
    except SquadAPIError as exc:
        logger.warning(
            "Dynamic VA assignment failed for %s (status %s): %s — saving without VA",
            transaction_ref,
            exc.status_code,
            exc,
        )

    # Persist escrow transaction
    escrow = EscrowTransaction(
        merchant_id=merchant_id,
        customer_id=customer.id,
        transaction_ref=transaction_ref,
        amount_kobo=amount_kobo,
        virtual_account_number=virtual_account_number,
        product_description=body.product_description,
        delivery_method=body.delivery_method,
        status=EscrowStatus.pending,
    )
    db.add(escrow)
    await db.flush()

    payment_url = f"{settings.FRONTEND_URL}/pay/{transaction_ref}"

    # Rough expires_at (24h from now)
    expires_at = (
        va_data.get("expiry_date")
        or va_data.get("expires_at")
        or None
    )

    return EscrowCreateResponse(
        transaction_ref=transaction_ref,
        virtual_account_number=virtual_account_number,
        payment_url=payment_url,
        amount_kobo=amount_kobo,
        amount_naira=body.amount_naira,
        expires_at=expires_at,
    )


# ── GET /escrow/{transaction_ref} — buyer view ─────────────────────────────────


@router.get("/{transaction_ref}", response_model=EscrowPublicView)
async def get_escrow_public(
    transaction_ref: str,
    db: AsyncSession = Depends(get_db),
) -> EscrowPublicView:
    """Public buyer-facing endpoint — no auth required."""
    result = await db.execute(
        select(EscrowTransaction)
        .where(EscrowTransaction.transaction_ref == transaction_ref)
        .options(selectinload(EscrowTransaction.merchant))
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail="Escrow transaction not found")

    return EscrowPublicView(
        transaction_ref=escrow.transaction_ref,
        merchant_business_name=escrow.merchant.business_name,
        amount_naira=escrow.amount_kobo / 100,
        product_description=escrow.product_description,
        virtual_account_number=escrow.virtual_account_number,
        bank_name="Squad/GTBank",
        status=escrow.status.value,
        created_at=escrow.created_at,
    )


# ── GET /escrow — merchant list ────────────────────────────────────────────────


@router.get("", response_model=EscrowListResponse)
async def list_escrows(
    page: int = 1,
    per_page: int = 20,
    merchant_id: uuid.UUID = Depends(_get_merchant_id),
    db: AsyncSession = Depends(get_db),
) -> EscrowListResponse:
    """List all escrow transactions for this merchant (paginated)."""
    offset = (page - 1) * per_page

    count_result = await db.execute(
        select(func.count(EscrowTransaction.id)).where(
            EscrowTransaction.merchant_id == merchant_id
        )
    )
    total = count_result.scalar_one() or 0

    rows_result = await db.execute(
        select(EscrowTransaction)
        .where(EscrowTransaction.merchant_id == merchant_id)
        .order_by(EscrowTransaction.created_at.desc())
        .offset(offset)
        .limit(per_page)
    )
    rows = rows_result.scalars().all()

    items = [
        EscrowMerchantRow(
            id=r.id,
            transaction_ref=r.transaction_ref,
            amount_kobo=r.amount_kobo,
            amount_naira=r.amount_kobo / 100,
            status=r.status.value,
            product_description=r.product_description,
            delivery_method=r.delivery_method,
            virtual_account_number=r.virtual_account_number,
            created_at=r.created_at,
            released_at=r.released_at,
        )
        for r in rows
    ]

    return EscrowListResponse(items=items, total=total, page=page, per_page=per_page)


# ── POST /escrow/{transaction_ref}/confirm-delivery ────────────────────────────


@router.post("/{transaction_ref}/confirm-delivery", status_code=200)
async def confirm_delivery(
    transaction_ref: str,
    background_tasks: BackgroundTasks,
    merchant_id: uuid.UUID = Depends(_get_merchant_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Merchant manually confirms delivery and triggers fund release.

    This is the fallback path if AI verification is too slow or inconclusive.
    ALWAYS calls squad.lookup_account before squad.transfer per SQUAD_REFERENCE.md.
    """
    result = await db.execute(
        select(EscrowTransaction)
        .where(EscrowTransaction.transaction_ref == transaction_ref)
        .options(selectinload(EscrowTransaction.merchant))
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail="Escrow transaction not found")

    if escrow.merchant_id != merchant_id:
        raise HTTPException(status_code=403, detail="This escrow does not belong to you")

    if escrow.status != EscrowStatus.funded:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot confirm delivery — current status is '{escrow.status.value}'. Must be 'funded'.",
        )

    merchant = escrow.merchant
    if not merchant.gtbank_account:
        raise HTTPException(
            status_code=422,
            detail="Merchant has no GTBank account configured. Please update your profile.",
        )

    # Lookup account → transfer (per SQUAD_REFERENCE.md: ALWAYS lookup first)
    squad = SquadClient()
    try:
        lookup = await squad.lookup_account(
            bank_code="000013",  # GTBank 6-digit
            account_number=merchant.gtbank_account,
        )
        account_name = (
            lookup.get("data", {}).get("account_name", "")
            or lookup.get("account_name", "")
        )
        if not account_name:
            raise HTTPException(
                status_code=502,
                detail="Could not verify merchant bank account name. Transfer aborted.",
            )

        transfer_ref = f"{settings.SQUAD_MERCHANT_ID}_{uuid.uuid4().hex}"
        await squad.transfer(
            transaction_ref=transfer_ref,
            amount_kobo=escrow.amount_kobo,
            bank_code="000013",
            account_number=merchant.gtbank_account,
            account_name=account_name,
            remark=f"SquadTrust escrow release for {transaction_ref}",
        )
    except SquadAPIError as exc:
        logger.error("Squad transfer failed for escrow %s: %s", transaction_ref, exc)
        raise HTTPException(
            status_code=502,
            detail=f"Fund transfer failed: {exc}",
        ) from exc

    # Update escrow status
    escrow.status = EscrowStatus.released
    escrow.released_by = "merchant"
    escrow.released_at = datetime.now(timezone.utc)
    escrow.delivery_confirmed_at = datetime.now(timezone.utc)
    await db.flush()

    # Recompute trust score in the background
    background_tasks.add_task(
        _background_recompute_trust, merchant_id=merchant_id
    )

    return {
        "status": "released",
        "transaction_ref": transaction_ref,
        "message": f"Funds released to {merchant.business_name}.",
    }


# ── POST /escrow/{transaction_ref}/buyer-confirm — buyer confirms receipt ──────


@router.post("/{transaction_ref}/buyer-confirm", status_code=200)
async def buyer_confirm(
    transaction_ref: str,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Buyer confirms they received the item — no merchant auth required.

    Triggers fund release to the merchant exactly like confirm-delivery.
    Only valid when escrow status is 'funded'.
    """
    result = await db.execute(
        select(EscrowTransaction)
        .where(EscrowTransaction.transaction_ref == transaction_ref)
        .options(selectinload(EscrowTransaction.merchant))
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail="Escrow transaction not found")

    if escrow.status != EscrowStatus.funded:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot confirm — current status is '{escrow.status.value}'. Must be 'funded'.",
        )

    merchant = escrow.merchant
    if not merchant.gtbank_account:
        raise HTTPException(
            status_code=422,
            detail="Merchant has no bank account configured. Contact the seller.",
        )

    squad = SquadClient()
    try:
        lookup = await squad.lookup_account(
            bank_code="000013",
            account_number=merchant.gtbank_account,
        )
        account_name = (
            lookup.get("data", {}).get("account_name", "")
            or lookup.get("account_name", "")
        )
        if not account_name:
            raise HTTPException(
                status_code=502,
                detail="Could not verify merchant bank account. Transfer aborted.",
            )

        transfer_ref = f"{settings.SQUAD_MERCHANT_ID}_{uuid.uuid4().hex}"
        await squad.transfer(
            transaction_ref=transfer_ref,
            amount_kobo=escrow.amount_kobo,
            bank_code="000013",
            account_number=merchant.gtbank_account,
            account_name=account_name,
            remark=f"SquadTrust buyer-confirmed release for {transaction_ref}",
        )
    except SquadAPIError as exc:
        logger.error("Squad transfer failed for buyer-confirm %s: %s", transaction_ref, exc)
        raise HTTPException(
            status_code=502,
            detail=f"Fund transfer failed: {exc}",
        ) from exc

    escrow.status = EscrowStatus.released
    escrow.released_by = "buyer"
    escrow.released_at = datetime.now(timezone.utc)
    escrow.delivery_confirmed_at = datetime.now(timezone.utc)
    await db.flush()

    background_tasks.add_task(
        _background_recompute_trust, merchant_id=merchant.id
    )

    return {
        "status": "released",
        "transaction_ref": transaction_ref,
        "message": f"Delivery confirmed. Funds released to {merchant.business_name}.",
    }


# ── POST /escrow/{transaction_ref}/verify-now — AI trigger ────────────────────


@router.post("/{transaction_ref}/verify-now", response_model=VerifyNowResponse)
async def verify_now(
    transaction_ref: str,
    db: AsyncSession = Depends(get_db),
) -> VerifyNowResponse:
    """Manually trigger AI delivery verification (demo endpoint).

    No auth guard — useful for demo control panel.
    Responds in < 10 seconds (8s internal timeout on the AI call).
    """
    from app.services.ai_verifier import verify_delivery  # avoid circular at module level

    result = await db.execute(
        select(EscrowTransaction).where(
            EscrowTransaction.transaction_ref == transaction_ref
        )
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail="Escrow transaction not found")

    verification = await verify_delivery(escrow.id, db)

    return VerifyNowResponse(
        verdict=verification.verdict,
        confidence=verification.confidence,
        reasoning=verification.reasoning,
        red_flags=verification.red_flags,
        signals_used=verification.signals_used,
        buyer_sentiment_score=verification.buyer_sentiment_score,
    )


# ── Internal helpers ───────────────────────────────────────────────────────────


async def _background_recompute_trust(merchant_id: uuid.UUID) -> None:
    """Fire-and-forget trust score recomputation after escrow release."""
    from app.db import AsyncSessionLocal  # avoid circular at module level

    async with AsyncSessionLocal() as session:
        try:
            await compute_trust_score(merchant_id, session)
            await session.commit()
        except Exception as exc:
            logger.error("Background trust recompute failed for merchant %s: %s", merchant_id, exc)
