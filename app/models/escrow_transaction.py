"""EscrowTransaction ORM model."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, String, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class EscrowStatus(str, enum.Enum):
    pending = "pending"
    funded = "funded"
    ai_verifying = "ai_verifying"
    released = "released"
    refunded = "refunded"
    expired = "expired"
    needs_review = "needs_review"
    refund_pending = "refund_pending"


class EscrowTransaction(Base):
    __tablename__ = "escrow_transactions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    merchant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("merchants.id"), nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id"), nullable=True, index=True
    )
    transaction_ref: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False, index=True
    )
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    virtual_account_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    product_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_method: Mapped[str | None] = mapped_column(String(50), nullable=True)
    status: Mapped[EscrowStatus] = mapped_column(
        Enum(EscrowStatus, name="escrow_status"),
        nullable=False,
        default=EscrowStatus.pending,
    )
    # Who triggered the release: "merchant" | "ai" | None
    released_by: Mapped[str | None] = mapped_column(String(20), nullable=True)
    refund_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    released_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    merchant: Mapped["Merchant"] = relationship(back_populates="escrow_transactions")  # noqa: F821
    customer: Mapped["Customer | None"] = relationship(back_populates="escrow_transactions")  # noqa: F821
    chat_logs: Mapped[list["ChatLog"]] = relationship(  # noqa: F821
        back_populates="escrow_transaction", lazy="select"
    )
    ai_verifications: Mapped[list["AIVerification"]] = relationship(  # noqa: F821
        back_populates="escrow_transaction", lazy="select"
    )

