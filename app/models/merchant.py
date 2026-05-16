"""Merchant ORM model."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class Merchant(Base):
    __tablename__ = "merchants"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    business_name: Mapped[str] = mapped_column(String(255), nullable=False)
    phone: Mapped[str] = mapped_column(String(20), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    bvn: Mapped[str | None] = mapped_column(String(11), nullable=True)
    gtbank_account: Mapped[str | None] = mapped_column(String(10), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    trust_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    # Relationships (referenced by FK models)
    escrow_transactions: Mapped[list["EscrowTransaction"]] = relationship(  # noqa: F821
        back_populates="merchant", lazy="select"
    )
    softpos_transactions: Mapped[list["SoftPosTransaction"]] = relationship(  # noqa: F821
        back_populates="merchant", lazy="select"
    )
    trust_score_history: Mapped[list["TrustScoreHistory"]] = relationship(  # noqa: F821
        back_populates="merchant", lazy="select"
    )
    loans: Mapped[list["Loan"]] = relationship(  # noqa: F821
        back_populates="merchant", lazy="select"
    )

