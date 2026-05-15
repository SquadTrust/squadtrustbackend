"""Initial schema — all tables.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-05-14
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    # Idempotent enum creation via DO block — PostgreSQL has no CREATE TYPE IF NOT EXISTS
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE escrow_status AS ENUM (
                'pending', 'funded', 'ai_verifying', 'released',
                'refunded', 'expired', 'needs_review', 'refund_pending'
            );
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE softpos_status AS ENUM ('pending', 'success', 'failed');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE chat_sender AS ENUM ('buyer', 'merchant', 'system');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)

    # Skip table creation if tables already exist (schema-present, alembic_version-missing)
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if "merchants" not in existing:
        op.create_table(
            "merchants",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column("business_name", sa.String(255), nullable=False),
            sa.Column("phone", sa.String(20), nullable=False),
            sa.Column("email", sa.String(255), nullable=False),
            sa.Column("bvn", sa.String(11), nullable=True),
            sa.Column("gtbank_account", sa.String(10), nullable=True),
            sa.Column("trust_score", sa.Integer, nullable=False, server_default="0"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("NOW()"),
            ),
            sa.UniqueConstraint("email", name="uq_merchants_email"),
        )

    if "customers" not in existing:
        op.create_table(
            "customers",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column("phone", sa.String(20), nullable=False),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("email", sa.String(255), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("NOW()"),
            ),
        )

    if "escrow_transactions" not in existing:
        op.create_table(
            "escrow_transactions",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column(
                "merchant_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("merchants.id"),
                nullable=False,
            ),
            sa.Column(
                "customer_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("customers.id"),
                nullable=True,
            ),
            sa.Column("transaction_ref", sa.String(255), nullable=False, unique=True),
            sa.Column("amount_kobo", sa.BigInteger, nullable=False),
            sa.Column("virtual_account_number", sa.String(20), nullable=True),
            sa.Column("product_description", sa.Text, nullable=True),
            sa.Column("delivery_method", sa.String(50), nullable=True),
            sa.Column(
                "status",
                postgresql.ENUM(
                    "pending", "funded", "ai_verifying", "released",
                    "refunded", "expired", "needs_review", "refund_pending",
                    name="escrow_status",
                    create_type=False,
                ),
                nullable=False,
                server_default="pending",
            ),
            sa.Column("released_by", sa.String(20), nullable=True),
            sa.Column("refund_reason", sa.Text, nullable=True),
            sa.Column("delivery_confirmed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("NOW()"),
            ),
        )
        op.create_index("ix_escrow_transactions_merchant_id", "escrow_transactions", ["merchant_id"])
        op.create_index("ix_escrow_transactions_transaction_ref", "escrow_transactions", ["transaction_ref"])

    if "softpos_transactions" not in existing:
        op.create_table(
            "softpos_transactions",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column(
                "merchant_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("merchants.id"),
                nullable=False,
            ),
            sa.Column("transaction_ref", sa.String(255), nullable=False, unique=True),
            sa.Column("amount_kobo", sa.BigInteger, nullable=False),
            sa.Column(
                "status",
                postgresql.ENUM("pending", "success", "failed", name="softpos_status", create_type=False),
                nullable=False,
                server_default="pending",
            ),
            sa.Column("card_last4", sa.String(4), nullable=True),
            sa.Column("error_code", sa.String(50), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("NOW()"),
            ),
        )
        op.create_index("ix_softpos_transactions_merchant_id", "softpos_transactions", ["merchant_id"])
        op.create_index("ix_softpos_transactions_transaction_ref", "softpos_transactions", ["transaction_ref"])

    if "chat_logs" not in existing:
        op.create_table(
            "chat_logs",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column(
                "escrow_transaction_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("escrow_transactions.id"),
                nullable=False,
            ),
            sa.Column(
                "sender",
                postgresql.ENUM("buyer", "merchant", "system", name="chat_sender", create_type=False),
                nullable=False,
            ),
            sa.Column("message", sa.Text, nullable=False),
            sa.Column("sentiment_score", sa.Float, nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("NOW()"),
            ),
        )
        op.create_index("ix_chat_logs_escrow_transaction_id", "chat_logs", ["escrow_transaction_id"])

    if "trust_score_history" not in existing:
        op.create_table(
            "trust_score_history",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column(
                "merchant_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("merchants.id"),
                nullable=False,
            ),
            sa.Column("score", sa.Integer, nullable=False),
            sa.Column(
                "components",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default="{}",
            ),
            sa.Column(
                "calculated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("NOW()"),
            ),
        )
        op.create_index("ix_trust_score_history_merchant_id", "trust_score_history", ["merchant_id"])


def downgrade() -> None:
    op.drop_table("trust_score_history")
    op.drop_table("chat_logs")
    op.drop_table("softpos_transactions")
    op.drop_table("escrow_transactions")
    op.drop_table("customers")
    op.drop_table("merchants")

    op.execute("DROP TYPE IF EXISTS chat_sender")
    op.execute("DROP TYPE IF EXISTS softpos_status")
    op.execute("DROP TYPE IF EXISTS escrow_status")
