"""ChatLog ORM model."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Enum, Float, ForeignKey, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class ChatSender(str, enum.Enum):
    buyer = "buyer"
    merchant = "merchant"
    system = "system"


class ChatLog(Base):
    __tablename__ = "chat_logs"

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
    sender: Mapped[ChatSender] = mapped_column(
        Enum(ChatSender, name="chat_sender"), nullable=False
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    # Buyer sentiment score computed by AI verifier: -1.0 (negative) to +1.0 (positive)
    sentiment_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    escrow_transaction: Mapped["EscrowTransaction"] = relationship(  # noqa: F821
        back_populates="chat_logs"
    )
