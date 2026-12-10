"""track refunds for unverified daily pay-in limit

Revision ID: 6a2cd1f48e31
Revises: 4f4d0bc7e6a1
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6a2cd1f48e31"
down_revision: str | None = "4f4d0bc7e6a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "payment_refunds",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("payment_id", sa.String(length=36), nullable=False),
        sa.Column("amount_kobo", sa.BigInteger(), nullable=False),
        sa.Column("provider_refund_id", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("last_error", sa.String(length=160), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount_kobo > 0", name="payment_refund_amount_positive"),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'pending', 'processed', "
            "'failed', 'unknown', 'needs_attention')",
            name="payment_refund_status_valid",
        ),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payment_id"),
        sa.UniqueConstraint("provider_refund_id"),
    )


def downgrade() -> None:
    op.drop_table("payment_refunds")
