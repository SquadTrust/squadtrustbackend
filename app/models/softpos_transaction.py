"""SoftPosTransaction ORM model."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class SoftPosStatus(str, enum.Enum):
    pending = "pending"
    success = "success"
    failed = "failed"


class SoftPosTransaction(Base):
    __tablename__ = "softpos_transactions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    merchant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("merchants.id"), nullable=False, index=True
    )
    transaction_ref: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False, index=True
    )
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[SoftPosStatus] = mapped_column(
        Enum(SoftPosStatus, name="softpos_status"),
        nullable=False,
        default=SoftPosStatus.pending,
    )
    card_last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    merchant: Mapped["Merchant"] = relationship(back_populates="softpos_transactions")  # noqa: F821
