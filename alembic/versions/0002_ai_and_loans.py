"""Add ai_verifications and loans tables.

Revision ID: 0002_ai_and_loans
Revises: 0001_initial_schema
Create Date: 2026-05-14
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_ai_and_loans"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Idempotent enum creation via DO block
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE loan_status AS ENUM ('approved', 'disbursed', 'repaid', 'defaulted');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)

    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if "ai_verifications" not in existing:
        op.create_table(
            "ai_verifications",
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
            sa.Column("verdict", sa.String(30), nullable=False),
            sa.Column("confidence", sa.Float, nullable=False),
            sa.Column("reasoning", sa.Text, nullable=False),
            sa.Column(
                "red_flags",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default="[]",
            ),
            sa.Column(
                "signals_used",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default="{}",
            ),
            sa.Column("raw_llm_response", sa.Text, nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("NOW()"),
            ),
        )
        op.create_index(
            "ix_ai_verifications_escrow_transaction_id",
            "ai_verifications",
            ["escrow_transaction_id"],
        )

    if "loans" not in existing:
        op.create_table(
            "loans",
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
            sa.Column("amount_naira", sa.Integer, nullable=False),
            sa.Column("tenor_days", sa.Integer, nullable=False),
            sa.Column(
                "status",
                postgresql.ENUM(
                    "approved", "disbursed", "repaid", "defaulted",
                    name="loan_status",
                    create_type=False,
                ),
                nullable=False,
                server_default="approved",
            ),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("disbursed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("NOW()"),
            ),
        )
        op.create_index("ix_loans_merchant_id", "loans", ["merchant_id"])


def downgrade() -> None:
    op.drop_table("loans")
    op.drop_table("ai_verifications")
    op.execute("DROP TYPE IF EXISTS loan_status")
