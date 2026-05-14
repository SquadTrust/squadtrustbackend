"""AIVerification ORM model — stores every run of the delivery verifier."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class AIVerification(Base):
    __tablename__ = "ai_verifications"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    escrow_transaction_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("escrow_transactions.id"),
        nullable=False,
        index=True,
    )
    verdict: Mapped[str] = mapped_column(
        String(30), nullable=False
    )  # approve_release | reject_release | needs_human_review
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    reasoning: Mapped[str] = mapped_column(Text, nullable=False)
    red_flags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    signals_used: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    raw_llm_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    escrow_transaction: Mapped["EscrowTransaction"] = relationship(  # noqa: F821
        back_populates="ai_verifications"
    )
