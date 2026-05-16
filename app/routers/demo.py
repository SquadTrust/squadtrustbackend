"""Demo router — endpoints for the demo control panel.

Endpoints:
  POST /demo/fund-escrow/{transaction_ref}   — simulate a payment (sandbox)
  POST /demo/load-scenario/{n}               — swap chat log for live demo escrow
  GET  /demo/scenarios                       — list available scenarios
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.ai_verification import AIVerification
from app.models.chat_log import ChatLog, ChatSender
from app.models.escrow_transaction import EscrowStatus, EscrowTransaction
from app.models.loan import Loan
from app.models.merchant import Merchant
from app.models.softpos_transaction import SoftPosStatus, SoftPosTransaction
from app.squad.client import SquadClient
from app.squad.exceptions import SquadAPIError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/demo", tags=["demo"])

# ── Chat scenarios for live demo ───────────────────────────────────────────────
# Per Prompt 3.3 spec: three distinct chat log scenarios

DEMO_SCENARIOS = {
    1: {
        "name": "Clear Delivery Confirmed",
        "description": "Buyer confirms receipt; logistics shows delivered.",
        "messages": [
            {"sender": ChatSender.buyer, "message": "Hi, just confirming I received the item. Thank you so much!"},
            {"sender": ChatSender.merchant, "message": "Great! Glad it arrived safely. Enjoy!"},
            {"sender": ChatSender.buyer, "message": "Got it this afternoon. Everything is perfect, exactly as described."},
            {"sender": ChatSender.merchant, "message": "Wonderful! Please leave a review when you get a chance."},
        ],
    },
    2: {
        "name": "Clear Dispute",
        "description": "Buyer says item was wrong; requests refund.",
        "messages": [
            {"sender": ChatSender.buyer, "message": "This is NOT what I ordered. The colour is completely wrong."},
            {"sender": ChatSender.merchant, "message": "I'm sorry, let me check what happened."},
            {"sender": ChatSender.buyer, "message": "I want a refund immediately. This is fraud. I'm reporting you."},
            {"sender": ChatSender.buyer, "message": "Cancel the order and refund my money now!"},
        ],
    },
    3: {
        "name": "Ambiguous — Package Not Arrived",
        "description": "Buyer asks for update; no logistics data.",
        "messages": [
            {"sender": ChatSender.buyer, "message": "Where is my package? It's been 3 days."},
            {"sender": ChatSender.merchant, "message": "Let me check with the courier. I'll update you shortly."},
            {"sender": ChatSender.buyer, "message": "Still waiting... is it coming today?"},
        ],
    },
}


@router.get("/scenarios")
async def list_scenarios() -> dict:
    """List available demo scenarios."""
    return {
        "scenarios": {
            k: {"name": v["name"], "description": v["description"]}
            for k, v in DEMO_SCENARIOS.items()
        }
    }


@router.post("/load-scenario/{n}")
async def load_scenario(
    n: int,
    transaction_ref: str,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Replace the chat log for a specific escrow with a demo scenario.

    Call before a live demo to ensure the AI verifier sees the right data.
    """
    if n not in DEMO_SCENARIOS:
        raise HTTPException(
            status_code=400,
            detail=f"Scenario {n} not found. Valid values: {list(DEMO_SCENARIOS.keys())}",
        )

    # Find escrow
    result = await db.execute(
        select(EscrowTransaction).where(
            EscrowTransaction.transaction_ref == transaction_ref
        )
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail=f"Escrow {transaction_ref} not found")

    # Delete existing chat logs
    existing = await db.execute(
        select(ChatLog).where(ChatLog.escrow_transaction_id == escrow.id)
    )
    for log in existing.scalars().all():
        await db.delete(log)
    await db.flush()

    # Add scenario messages
    scenario = DEMO_SCENARIOS[n]
    for msg in scenario["messages"]:
        chat_log = ChatLog(
            escrow_transaction_id=escrow.id,
            sender=msg["sender"],
            message=msg["message"],
        )
        db.add(chat_log)
    await db.flush()

    logger.info(
        "Demo scenario %d ('%s') loaded for escrow %s",
        n,
        scenario["name"],
        transaction_ref,
    )

    return {
        "status": "ok",
        "scenario": n,
        "name": scenario["name"],
        "messages_loaded": len(scenario["messages"]),
        "escrow": transaction_ref,
    }


@router.post("/fund-escrow/{transaction_ref}")
async def fund_escrow(
    transaction_ref: str,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Simulate a payment for a pending escrow (sandbox demo only).

    If a virtual_account_number is present, calls Squad's simulate endpoint.
    Otherwise marks the escrow as funded directly — bypasses Squad VA requirement
    so the demo works even when Dynamic VA creation is blocked by KYC.
    """
    result = await db.execute(
        select(EscrowTransaction).where(
            EscrowTransaction.transaction_ref == transaction_ref
        )
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail=f"Escrow {transaction_ref} not found")

    if escrow.status != EscrowStatus.pending:
        raise HTTPException(
            status_code=409,
            detail=f"Escrow is already '{escrow.status.value}', not 'pending'.",
        )

    # Try Squad simulate if we have a real VA; fall back to direct DB update
    if escrow.virtual_account_number:
        squad = SquadClient()
        try:
            await squad.simulate_payment(
                virtual_account_number=escrow.virtual_account_number,
                amount_kobo=escrow.amount_kobo,
            )
            logger.info(
                "Demo: simulated Squad payment ₦%.2f → VA %s for escrow %s",
                escrow.amount_kobo / 100,
                escrow.virtual_account_number,
                transaction_ref,
            )
        except SquadAPIError as exc:
            logger.warning(
                "Squad simulate failed (%s) — falling back to direct DB fund for %s",
                exc,
                transaction_ref,
            )

    # Mark funded (webhook would normally do this; demo shortcut)
    escrow.status = EscrowStatus.funded
    await db.flush()

    logger.info(
        "Demo: escrow %s marked as funded (₦%.2f)",
        transaction_ref,
        escrow.amount_kobo / 100,
    )

    return {
        "status": "funded",
        "transaction_ref": transaction_ref,
        "amount_naira": escrow.amount_kobo / 100,
    }


@router.get("/state")
async def get_demo_state(db: AsyncSession = Depends(get_db)) -> dict:
    """Returns all merchants with their recent transactions for the demo control panel."""
    merchants_result = await db.execute(
        select(Merchant).order_by(Merchant.created_at.asc())
    )
    merchants = merchants_result.scalars().all()

    output = []
    for merchant in merchants:
        # Last 5 escrow transactions
        escrow_result = await db.execute(
            select(EscrowTransaction)
            .where(EscrowTransaction.merchant_id == merchant.id)
            .order_by(EscrowTransaction.created_at.desc())
            .limit(5)
        )
        escrow_txns = escrow_result.scalars().all()

        # Last 5 softpos transactions
        spos_result = await db.execute(
            select(SoftPosTransaction)
            .where(SoftPosTransaction.merchant_id == merchant.id)
            .order_by(SoftPosTransaction.created_at.desc())
            .limit(5)
        )
        spos_txns = spos_result.scalars().all()

        output.append(
            {
                "id": str(merchant.id),
                "name": merchant.business_name,
                "phone": merchant.phone,
                "trust_score": merchant.trust_score,
                "escrow_transactions": [
                    {
                        "transaction_ref": t.transaction_ref,
                        "amount_naira": t.amount_kobo / 100,
                        "status": t.status.value,
                        "created_at": t.created_at.isoformat(),
                    }
                    for t in escrow_txns
                ],
                "softpos_transactions": [
                    {
                        "transaction_ref": t.transaction_ref,
                        "amount_naira": t.amount_kobo / 100,
                        "status": t.status.value,
                        "created_at": t.created_at.isoformat(),
                    }
                    for t in spos_txns
                ],
            }
        )

    return {"merchants": output}


@router.post("/reset")
async def reset_demo(db: AsyncSession = Depends(get_db)) -> dict:
    """Wipe all escrow transactions, softpos transactions, loans, chat logs, ai_verifications.

    Keeps merchant accounts intact. Resets merchant trust_score to 0.
    """
    deleted_counts: dict[str, int] = {}

    # Delete in dependency order to avoid FK violations
    result = await db.execute(delete(AIVerification))
    deleted_counts["ai_verifications"] = result.rowcount  # type: ignore[union-attr]

    result = await db.execute(delete(ChatLog))
    deleted_counts["chat_logs"] = result.rowcount  # type: ignore[union-attr]

    result = await db.execute(delete(EscrowTransaction))
    deleted_counts["escrow_transactions"] = result.rowcount  # type: ignore[union-attr]

    result = await db.execute(delete(SoftPosTransaction))
    deleted_counts["softpos_transactions"] = result.rowcount  # type: ignore[union-attr]

    result = await db.execute(delete(Loan))
    deleted_counts["loans"] = result.rowcount  # type: ignore[union-attr]

    # Reset all merchant trust scores to 0
    merchants_result = await db.execute(select(Merchant))
    merchants = merchants_result.scalars().all()
    for merchant in merchants:
        merchant.trust_score = 0
    await db.flush()

    total_deleted = sum(deleted_counts.values())

    logger.info(
        "Demo reset: deleted %d records across all tables. Counts: %s",
        total_deleted,
        deleted_counts,
    )

    return {
        "status": "reset",
        "deleted": deleted_counts,
        "total_deleted": total_deleted,
        "merchants_kept": len(merchants),
    }


@router.post("/trigger-softpos/{transaction_ref}")
async def trigger_softpos_success(
    transaction_ref: str,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Mark a pending SoftPOS transaction as successful (demo only)."""
    result = await db.execute(
        select(SoftPosTransaction).where(
            SoftPosTransaction.transaction_ref == transaction_ref
        )
    )
    tx = result.scalar_one_or_none()
    if not tx:
        raise HTTPException(
            status_code=404,
            detail=f"SoftPOS transaction {transaction_ref} not found",
        )
    if tx.status != SoftPosStatus.pending:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Transaction is already '{tx.status.value}' — only pending transactions "
                "can be force-succeeded."
            ),
        )

    tx.status = SoftPosStatus.success
    await db.flush()

    logger.info("Demo: SoftPOS %s force-set to success", transaction_ref)

    return {
        "status": "ok",
        "transaction_ref": transaction_ref,
        "new_status": tx.status.value,
        "amount_naira": tx.amount_kobo / 100,
        "merchant_id": str(tx.merchant_id),
    }
