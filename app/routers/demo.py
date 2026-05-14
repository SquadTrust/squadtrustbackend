"""Demo router — endpoints for the demo control panel.

Endpoints:
  POST /demo/fund-escrow/{transaction_ref}   — simulate a payment (sandbox)
  POST /demo/load-scenario/{n}               — swap chat log for live demo escrow
  GET  /demo/scenarios                       — list available scenarios
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.chat_log import ChatLog, ChatSender
from app.models.escrow_transaction import EscrowTransaction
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
    """Simulate a Squad Dynamic VA payment for a pending escrow (sandbox only).

    Uses POST /virtual-account/simulate/payment per SQUAD_REFERENCE.md §6.5.
    """
    result = await db.execute(
        select(EscrowTransaction).where(
            EscrowTransaction.transaction_ref == transaction_ref
        )
    )
    escrow = result.scalar_one_or_none()
    if not escrow:
        raise HTTPException(status_code=404, detail=f"Escrow {transaction_ref} not found")

    if not escrow.virtual_account_number:
        raise HTTPException(
            status_code=422,
            detail="This escrow has no virtual_account_number. Create it first via POST /escrow/create.",
        )

    squad = SquadClient()
    try:
        response = await squad.simulate_payment(
            virtual_account_number=escrow.virtual_account_number,
            amount_kobo=escrow.amount_kobo,
        )
        logger.info(
            "Demo: simulated payment of ₦%.2f to VA %s for escrow %s",
            escrow.amount_kobo / 100,
            escrow.virtual_account_number,
            transaction_ref,
        )
        return {
            "status": "simulated",
            "virtual_account_number": escrow.virtual_account_number,
            "amount_naira": escrow.amount_kobo / 100,
            "squad_response": response,
        }
    except SquadAPIError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Squad simulation failed: {exc}",
        ) from exc
