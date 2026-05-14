"""Models package — import all models so Alembic autogenerate sees them."""

from app.models.merchant import Merchant
from app.models.customer import Customer
from app.models.escrow_transaction import EscrowTransaction, EscrowStatus
from app.models.softpos_transaction import SoftPosTransaction, SoftPosStatus
from app.models.chat_log import ChatLog, ChatSender
from app.models.trust_score import TrustScoreHistory
from app.models.ai_verification import AIVerification
from app.models.loan import Loan, LoanStatus

__all__ = [
    "Merchant",
    "Customer",
    "EscrowTransaction",
    "EscrowStatus",
    "SoftPosTransaction",
    "SoftPosStatus",
    "ChatLog",
    "ChatSender",
    "TrustScoreHistory",
    "AIVerification",
    "Loan",
    "LoanStatus",
]

