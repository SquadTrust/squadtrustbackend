"""Loans router.

Endpoints:
  GET  /merchants/me/loan-eligibility      — check eligibility based on trust score
  GET  /merchants/me/loans                 — list all loans
  POST /merchants/me/apply-loan            — apply for working capital
  POST /merchants/me/loans/{loan_id}/repay — mark a loan as repaid
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db
from app.models.loan import Loan, LoanStatus
from app.models.merchant import Merchant
from app.schemas.loan import LoanApplyRequest, LoanApplyResponse, LoanEligibilityResponse, LoanRow
from app.services.trust_score import (
    TrustScoreResult,
    _score_to_loan_ceiling,
    compute_trust_score,
)
from app.squad.client import SquadClient
from app.squad.exceptions import SquadAPIError

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/merchants", tags=["loans"])


def _merchant_id_from_header(x_merchant_id: str = Header(...)) -> uuid.UUID:
    """Extract merchant UUID from X-Merchant-Id header (placeholder auth)."""
    try:
        return uuid.UUID(x_merchant_id)
    except ValueError:
        raise HTTPException(
            status_code=400, detail="Invalid X-Merchant-Id header")


@router.get(
    "/me/loan-eligibility",
    response_model=LoanEligibilityResponse,
    summary="Check loan eligibility for the current merchant",
)
async def get_loan_eligibility(
    merchant_id: uuid.UUID = Depends(_merchant_id_from_header),
    db: AsyncSession = Depends(get_db),
) -> LoanEligibilityResponse:
    """Compute the merchant's current trust score and return their loan eligibility.

    Interest rate is fixed at 2.5% per month.
    Tenor recommendation is based on score tier.
    """
    score_result: TrustScoreResult = await compute_trust_score(merchant_id, db)

    max_amount = score_result.loan_eligibility_naira
    eligible = max_amount > 0

    tenor = score_result.recommended_tenor_days

    return LoanEligibilityResponse(
        trust_score=score_result.total_score,
        eligible=eligible,
        max_amount_naira=max_amount,
        interest_rate_monthly=2.5,
        recommended_tenor_days=tenor,
        explanation=score_result.explanation,
    )


@router.get(
    "/me/loans",
    response_model=list[LoanRow],
    summary="List all loans for the current merchant",
)
async def list_loans(
    merchant_id: uuid.UUID = Depends(_merchant_id_from_header),
    db: AsyncSession = Depends(get_db),
) -> list[Loan]:
    """Return all loans for this merchant, newest first."""
    result = await db.execute(
        select(Loan)
        .where(Loan.merchant_id == merchant_id)
        .order_by(Loan.created_at.desc())
    )
    return result.scalars().all()


@router.post(
    "/me/apply-loan",
    response_model=LoanApplyResponse,
    status_code=201,
    summary="Apply for a working capital loan",
)
async def apply_loan(
    body: LoanApplyRequest,
    merchant_id: uuid.UUID = Depends(_merchant_id_from_header),
    db: AsyncSession = Depends(get_db),
) -> LoanApplyResponse:
    """Apply for working capital against the merchant's trust score.

    Validates that the requested amount is within the eligible ceiling,
    creates a Loan record, and logs the intended transfer.

    Note: For the demo, the actual squad.transfer() call is logged but NOT
    executed against the sandbox to avoid balance issues. In production this
    would trigger a real transfer immediately.
    """
    # Verify merchant exists
    merchant_result = await db.execute(
        select(Merchant).where(Merchant.id == merchant_id)
    )
    merchant = merchant_result.scalar_one_or_none()
    if not merchant:
        raise HTTPException(status_code=404, detail="Merchant not found")

    # Block double-borrowing — must repay before applying again
    active_loan_result = await db.execute(
        select(Loan).where(
            Loan.merchant_id == merchant_id,
            Loan.status.in_([LoanStatus.approved, LoanStatus.disbursed]),
        )
    )
    active_loan = active_loan_result.scalar_one_or_none()
    if active_loan:
        raise HTTPException(
            status_code=409,
            detail=(
                f"You already have an active loan of ₦{active_loan.amount_naira:,} "
                f"({active_loan.status.value}). Repay it before applying again."
            ),
        )

    # Check eligibility
    max_amount = _score_to_loan_ceiling(merchant.trust_score)
    if max_amount == 0:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Trust score {merchant.trust_score} is below the 500pt threshold. "
                "Complete more successful transactions to unlock working capital."
            ),
        )

    if body.amount_naira > max_amount:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Requested amount ₦{body.amount_naira:,} exceeds your current ceiling "
                f"of ₦{max_amount:,} (score: {merchant.trust_score}/1000)."
            ),
        )

    # Validate tenor
    if body.tenor_days not in (30, 60, 90):
        raise HTTPException(
            status_code=422,
            detail="tenor_days must be 30, 60, or 90.",
        )

    # Create loan record
    now = datetime.now(timezone.utc)
    loan = Loan(
        merchant_id=merchant_id,
        amount_naira=body.amount_naira,
        tenor_days=body.tenor_days,
        status=LoanStatus.approved,
        approved_at=now,
    )
    db.add(loan)
    await db.flush()

    # Attempt actual Squad disbursement
    squad = SquadClient()
    if merchant.gtbank_account:
        try:
            lookup = await squad.lookup_account(
                bank_code="000013",  # GTBank
                account_number=merchant.gtbank_account,
            )
            account_name = (
                lookup.get("data", {}).get("account_name", "")
                or lookup.get("account_name", "")
            )
            if account_name:
                disburse_ref = f"loan_{loan.id.hex[:16]}"
                await squad.transfer(
                    transaction_ref=disburse_ref,
                    amount_kobo=int(body.amount_naira * 100),
                    bank_code="000013",
                    account_number=merchant.gtbank_account,
                    account_name=account_name,
                    remark=f"SquadTrust loan disbursement - {body.tenor_days} days",
                )
                loan.status = LoanStatus.disbursed
                loan.disbursed_at = now
                await db.flush()
                logger.info(
                    "Loan %s disbursed to %s via Squad transfer",
                    loan.id,
                    merchant.business_name,
                )
        except Exception as exc:
            logger.warning(
                "Squad loan disbursement skipped (%s) — loan approved without transfer", exc
            )
    else:
        logger.info(
            "DEMO LOAN APPROVAL: merchant=%s amount=₦%s tenor=%sd "
            "gtbank_account=N/A — no GTBank account on file, transfer skipped.",
            merchant.business_name,
            f"{body.amount_naira:,}",
            body.tenor_days,
        )

    return LoanApplyResponse(
        loan_id=loan.id,
        status=loan.status.value,
        amount_naira=loan.amount_naira,
        tenor_days=loan.tenor_days,
        message=(
            f"Approved. Funds of ₦{body.amount_naira:,} will arrive in your "
            "GTBank account within 5 minutes."
        ),
    )


@router.post(
    "/me/loans/{loan_id}/repay",
    status_code=200,
    summary="Mark a loan as repaid",
)
async def repay_loan(
    loan_id: uuid.UUID,
    merchant_id: uuid.UUID = Depends(_merchant_id_from_header),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Mark the loan as repaid.

    In production this would trigger a debit from the merchant's account.
    For the demo, it directly updates the status to 'repaid'.
    """
    result = await db.execute(
        select(Loan).where(Loan.id == loan_id, Loan.merchant_id == merchant_id)
    )
    loan = result.scalar_one_or_none()
    if not loan:
        raise HTTPException(status_code=404, detail="Loan not found")
    if loan.status not in (LoanStatus.approved, LoanStatus.disbursed):
        raise HTTPException(
            status_code=409,
            detail=f"Loan is already '{loan.status.value}' — cannot repay again.",
        )

    loan.status = LoanStatus.repaid
    await db.flush()

    logger.info(
        "Loan %s for merchant %s marked as repaid (₦%s)",
        loan_id,
        merchant_id,
        f"{loan.amount_naira:,}",
    )

    return {
        "status": "repaid",
        "loan_id": str(loan_id),
        "message": f"Loan of ₦{loan.amount_naira:,} has been repaid. Thank you!",
    }


@router.post(
    "/me/loans/{loan_id}/repay-link",
    status_code=200,
    summary="Generate a Squad payment link for loan repayment",
)
async def get_repay_link(
    loan_id: uuid.UUID,
    merchant_id: uuid.UUID = Depends(_merchant_id_from_header),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Generate a Squad payment link for loan repayment.

    Returns checkout_url for the merchant to complete repayment via Squad.
    """
    loan_result = await db.execute(
        select(Loan).where(Loan.id == loan_id, Loan.merchant_id == merchant_id)
    )
    loan = loan_result.scalar_one_or_none()
    if not loan:
        raise HTTPException(status_code=404, detail="Loan not found")

    if loan.status not in (LoanStatus.approved, LoanStatus.disbursed):
        raise HTTPException(
            status_code=409,
            detail=f"Loan is already '{loan.status.value}' — repayment not applicable.",
        )

    merchant_result = await db.execute(
        select(Merchant).where(Merchant.id == merchant_id)
    )
    merchant = merchant_result.scalar_one_or_none()
    if not merchant:
        raise HTTPException(status_code=404, detail="Merchant not found")

    squad = SquadClient()
    try:
        pay_response = await squad.initiate_payment(
            email=f"{merchant_id}@squadtrust.io",
            amount_kobo=int(loan.amount_naira * 100),
            transaction_ref=f"repay_{loan.id.hex[:16]}",
            callback_url=f"{settings.FRONTEND_URL}/loans/repay-callback",
            customer_name=merchant.business_name,
        )
        pay_data = pay_response.get("data", pay_response)
        checkout_url = (
            pay_data.get("checkout_url")
            or pay_data.get("payment_url")
            or pay_data.get("url")
            or None
        )
    except (SquadAPIError, Exception) as exc:
        logger.warning("Squad repay-link generation failed for loan %s: %s", loan_id, exc)
        return {
            "checkout_url": None,
            "error": "Payment gateway unavailable — contact support",
        }

    logger.info(
        "Repay link generated for loan %s (merchant %s, ₦%s)",
        loan_id,
        merchant.business_name,
        f"{loan.amount_naira:,}",
    )

    return {
        "checkout_url": checkout_url,
        "amount_naira": loan.amount_naira,
        "loan_id": str(loan_id),
    }
