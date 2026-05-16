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
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.db import get_db
from app.models.customer import Customer
from app.models.escrow_transaction import EscrowStatus, EscrowTransaction
from app.models.merchant import Merchant
from app.models.chat_log import ChatLog, ChatSender
from app.schemas.escrow import (
    ChatHistoryResponse,
    ChatMessageCreate,
    ChatMessageOut,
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
        .options(
            selectinload(EscrowTransaction.merchant),
            selectinload(EscrowTransaction.ai_verifications),
        )
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail="Escrow transaction not found")

    latest_ai = (
        sorted(escrow.ai_verifications, key=lambda a: a.created_at)[-1]
        if escrow.ai_verifications
        else None
    )

    return EscrowPublicView(
        transaction_ref=escrow.transaction_ref,
        merchant_business_name=escrow.merchant.business_name,
        amount_naira=escrow.amount_kobo / 100,
        product_description=escrow.product_description,
        virtual_account_number=escrow.virtual_account_number,
        bank_name="Squad/GTBank",
        status=escrow.status.value,
        created_at=escrow.created_at,
        released_by=escrow.released_by,
        refund_reason=escrow.refund_reason,
        ai_verdict=latest_ai.verdict if latest_ai else None,
        ai_confidence=latest_ai.confidence if latest_ai else None,
        ai_reasoning=latest_ai.reasoning if latest_ai else None,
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
        .options(selectinload(EscrowTransaction.ai_verifications))
        .order_by(EscrowTransaction.created_at.desc())
        .offset(offset)
        .limit(per_page)
    )
    rows = rows_result.scalars().all()

    items = []
    for r in rows:
        latest_ai = (
            sorted(r.ai_verifications, key=lambda a: a.created_at)[-1]
            if r.ai_verifications
            else None
        )
        items.append(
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
                released_by=r.released_by,
                refund_reason=r.refund_reason,
                ai_verdict=latest_ai.verdict if latest_ai else None,
                ai_confidence=latest_ai.confidence if latest_ai else None,
            )
        )

    return EscrowListResponse(items=items, total=total, page=page, per_page=per_page)


# ── POST /escrow/{transaction_ref}/confirm-delivery ────────────────────────────


@router.post("/{transaction_ref}/confirm-delivery", status_code=200)
async def confirm_delivery(
    transaction_ref: str,
    background_tasks: BackgroundTasks,
    merchant_id: uuid.UUID = Depends(_get_merchant_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Merchant confirms delivery — runs AI verification inline, then releases funds.

    Flow:
      1. AI analyses chat + logistics (up to 8 s, verdict stored for the detail screen).
      2. If AI already auto-released with high confidence, return immediately (no double transfer).
      3. Otherwise merchant override: release regardless of AI verdict.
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

    if escrow.status not in (EscrowStatus.funded, EscrowStatus.needs_review, EscrowStatus.ai_verifying):
        raise HTTPException(
            status_code=409,
            detail=f"Cannot confirm delivery — current status is '{escrow.status.value}'.",
        )

    merchant = escrow.merchant

    # 1. Run AI verification inline so the verdict is stored and visible on the detail screen.
    #    This may auto-release if confidence > 0.75 (sets released_by = "ai").
    from app.services.ai_verifier import verify_delivery  # avoid circular at module level

    ai_verdict: Optional[str] = None
    ai_confidence: Optional[float] = None
    try:
        ai_result = await verify_delivery(escrow.id, db)
        ai_verdict = ai_result.verdict
        ai_confidence = ai_result.confidence
    except Exception as exc:
        logger.warning(
            "AI verification failed during merchant confirm for %s: %s — proceeding with manual release",
            transaction_ref,
            exc,
        )

    # 2. Refresh — AI may have already released the escrow with a Squad transfer.
    await db.refresh(escrow)
    if escrow.status == EscrowStatus.released:
        background_tasks.add_task(_background_recompute_trust, merchant_id=merchant_id)
        return {
            "status": "released",
            "transaction_ref": transaction_ref,
            "message": f"Funds released to {merchant.business_name} (AI verified).",
            "ai_verdict": ai_verdict,
            "ai_confidence": ai_confidence,
        }

    # 3. Merchant override: release regardless of AI verdict.
    #    Best-effort Squad payout — sandbox may not have payout enabled.
    squad = SquadClient()
    if merchant.gtbank_account:
        try:
            lookup = await squad.lookup_account(
                bank_code="000013",
                account_number=merchant.gtbank_account,
            )
            account_name = (
                lookup.get("data", {}).get("account_name", "")
                or lookup.get("account_name", "")
            )
            if account_name:
                transfer_ref = f"{settings.SQUAD_MERCHANT_ID}_{uuid.uuid4().hex}"
                await squad.transfer(
                    transaction_ref=transfer_ref,
                    amount_kobo=escrow.amount_kobo,
                    bank_code="000013",
                    account_number=merchant.gtbank_account,
                    account_name=account_name,
                    remark=f"SquadTrust escrow release for {transaction_ref}",
                )
                logger.info("Squad transfer succeeded for escrow %s", transaction_ref)
        except SquadAPIError as exc:
            logger.warning(
                "Squad transfer skipped for escrow %s (sandbox limitation: %s) — marking released anyway",
                transaction_ref,
                exc,
            )

    escrow.status = EscrowStatus.released
    escrow.released_by = "merchant"
    escrow.released_at = datetime.now(timezone.utc)
    escrow.delivery_confirmed_at = datetime.now(timezone.utc)
    await db.flush()

    background_tasks.add_task(_background_recompute_trust, merchant_id=merchant_id)

    return {
        "status": "released",
        "transaction_ref": transaction_ref,
        "message": f"Funds released to {merchant.business_name}.",
        "ai_verdict": ai_verdict,
        "ai_confidence": ai_confidence,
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

    # Best-effort Squad payout — sandbox may not have payout enabled
    squad = SquadClient()
    if merchant.gtbank_account:
        try:
            lookup = await squad.lookup_account(
                bank_code="000013",
                account_number=merchant.gtbank_account,
            )
            account_name = (
                lookup.get("data", {}).get("account_name", "")
                or lookup.get("account_name", "")
            )
            if account_name:
                transfer_ref = f"{settings.SQUAD_MERCHANT_ID}_{uuid.uuid4().hex}"
                await squad.transfer(
                    transaction_ref=transfer_ref,
                    amount_kobo=escrow.amount_kobo,
                    bank_code="000013",
                    account_number=merchant.gtbank_account,
                    account_name=account_name,
                    remark=f"SquadTrust buyer-confirmed release for {transaction_ref}",
                )
                logger.info("Squad transfer succeeded for buyer-confirm %s", transaction_ref)
        except SquadAPIError as exc:
            logger.warning(
                "Squad transfer skipped for buyer-confirm %s (sandbox limitation: %s) — marking released anyway",
                transaction_ref,
                exc,
            )

    # Always mark released — Squad payout is best-effort in sandbox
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


# ── POST /escrow/{transaction_ref}/chat — send message ─────────────────────────


@router.post("/{transaction_ref}/chat", response_model=ChatMessageOut, status_code=201)
async def send_chat_message(
    transaction_ref: str,
    body: ChatMessageCreate,
    background_tasks: BackgroundTasks,
    x_merchant_id: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
) -> ChatMessageOut:
    """Send a chat message for an escrow transaction.

    - Buyer: no auth required (URL possession is the token)
    - Merchant: must provide X-Merchant-Id header matching the escrow owner
    - Voice: is_voice=True stores message with [Voice] prefix for AI tone analysis
    - Auto-triggers AI verification when funded + ≥2 buyer messages exist
    """
    result = await db.execute(
        select(EscrowTransaction).where(
            EscrowTransaction.transaction_ref == transaction_ref
        )
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail="Escrow transaction not found")

    if body.sender == "merchant":
        if not x_merchant_id:
            raise HTTPException(status_code=403, detail="X-Merchant-Id header required for merchant messages")
        try:
            mid = uuid.UUID(x_merchant_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid X-Merchant-Id")
        if mid != escrow.merchant_id:
            raise HTTPException(status_code=403, detail="This escrow does not belong to you")

    stored_message = f"[Voice] {body.message}" if body.is_voice else body.message

    # Attach file if provided (and not an encrypted message — encryption bundles the attachment)
    if body.attachment_data and not body.message.startswith("ENC:"):
        # Extract mime type from data URL: "data:image/jpeg;base64,..." → "image/jpeg"
        mime = "application/octet-stream"
        if body.attachment_data.startswith("data:"):
            try:
                mime = body.attachment_data.split(";")[0][5:]  # strip "data:"
            except Exception:
                pass
        filename = body.attachment_filename or "attachment"
        att_tag = f"[ATT:{mime}:{filename}]{body.attachment_data}"
        if stored_message:
            stored_message = f"{stored_message}\n{att_tag}"
        else:
            stored_message = att_tag

    chat = ChatLog(
        escrow_transaction_id=escrow.id,
        sender=ChatSender(body.sender),
        message=stored_message,
    )
    db.add(chat)
    await db.flush()

    # Auto-trigger AI after a buyer message if escrow is funded and ≥2 messages exist
    if escrow.status == EscrowStatus.funded and body.sender == "buyer":
        count_result = await db.execute(
            select(func.count(ChatLog.id)).where(
                ChatLog.escrow_transaction_id == escrow.id
            )
        )
        msg_count = count_result.scalar_one() or 0
        if msg_count >= 2:
            background_tasks.add_task(_background_ai_verify, escrow_id=escrow.id)

    return ChatMessageOut(
        id=chat.id,
        sender=chat.sender.value,
        message=body.message,
        is_voice=body.is_voice,
        is_encrypted=body.message.startswith("ENC:"),
        has_attachment=bool(body.attachment_data),
        attachment_filename=body.attachment_filename,
        attachment_data=body.attachment_data,
        sentiment_score=chat.sentiment_score,
        created_at=chat.created_at,
    )


# ── GET /escrow/{transaction_ref}/chat — get history ──────────────────────────


@router.get("/{transaction_ref}/chat", response_model=ChatHistoryResponse)
async def get_chat_history(
    transaction_ref: str,
    db: AsyncSession = Depends(get_db),
) -> ChatHistoryResponse:
    """Get chat history for an escrow transaction. Public, no auth required."""
    result = await db.execute(
        select(EscrowTransaction).where(
            EscrowTransaction.transaction_ref == transaction_ref
        )
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail="Escrow transaction not found")

    logs_result = await db.execute(
        select(ChatLog)
        .where(ChatLog.escrow_transaction_id == escrow.id)
        .order_by(ChatLog.created_at.asc())
    )
    logs = logs_result.scalars().all()

    messages = []
    for log in logs:
        raw = log.message
        is_encrypted = raw.startswith("ENC:")
        has_attachment = False
        attachment_filename = None
        attachment_data = None
        is_voice = raw.startswith("[Voice] ")

        if is_encrypted:
            # Don't parse — return ciphertext as-is
            clean_msg = raw
        elif is_voice:
            clean_msg = raw[8:]
            # Check for attachment after voice text
            if "\n[ATT:" in clean_msg:
                parts = clean_msg.split("\n[ATT:", 1)
                clean_msg = parts[0]
                att_part = parts[1]
                # att_part = "mime:filename]data"
                try:
                    meta, att_data = att_part.split("]", 1)
                    att_parts = meta.split(":", 1)
                    attachment_filename = att_parts[1] if len(att_parts) > 1 else "attachment"
                    attachment_data = att_data
                    has_attachment = True
                except Exception:
                    pass
        else:
            # May have attachment
            if raw.startswith("[ATT:"):
                # Attachment only (no text)
                try:
                    meta_end = raw.index("]")
                    meta = raw[5:meta_end]  # strip "[ATT:"
                    att_data = raw[meta_end + 1:]
                    att_parts = meta.split(":", 1)
                    attachment_filename = att_parts[1] if len(att_parts) > 1 else "attachment"
                    attachment_data = att_data
                    has_attachment = True
                    clean_msg = ""
                except Exception:
                    clean_msg = raw
            elif "\n[ATT:" in raw:
                parts = raw.split("\n[ATT:", 1)
                clean_msg = parts[0]
                att_part = parts[1]
                try:
                    meta, att_data = att_part.split("]", 1)
                    att_parts = meta.split(":", 1)
                    attachment_filename = att_parts[1] if len(att_parts) > 1 else "attachment"
                    attachment_data = att_data
                    has_attachment = True
                except Exception:
                    pass
            else:
                clean_msg = raw

        messages.append(
            ChatMessageOut(
                id=log.id,
                sender=log.sender.value,
                message=clean_msg,
                is_voice=is_voice,
                is_encrypted=is_encrypted,
                has_attachment=has_attachment,
                attachment_filename=attachment_filename,
                attachment_data=attachment_data,
                sentiment_score=log.sentiment_score,
                created_at=log.created_at,
            )
        )

    return ChatHistoryResponse(messages=messages, total=len(messages))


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


async def _background_ai_verify(escrow_id: uuid.UUID) -> None:
    """Fire-and-forget AI delivery verification triggered after chat activity."""
    from app.db import AsyncSessionLocal
    from app.services.ai_verifier import verify_delivery

    async with AsyncSessionLocal() as session:
        try:
            await verify_delivery(escrow_id, session)
            await session.commit()
        except Exception as exc:
            logger.error("Background AI verify failed for escrow %s: %s", escrow_id, exc)
