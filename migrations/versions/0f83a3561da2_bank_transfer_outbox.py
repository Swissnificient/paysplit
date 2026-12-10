"""add bank transfer outbox

Revision ID: 0f83a3561da2
Revises: 2a68ed80924d
Create Date: 2026-12-09
"""

from typing import Sequence, Union
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision: str = "0f83a3561da2"
down_revision: Union[str, None] = "2a68ed80924d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bank_transfers",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("split_allocation_id", sa.String(length=36), nullable=False),
        sa.Column("beneficiary_id", sa.String(length=36), nullable=False),
        sa.Column("provider_reference", sa.String(length=64), nullable=False),
        sa.Column("recipient_code", sa.String(length=100), nullable=True),
        sa.Column("provider_transfer_code", sa.String(length=100), nullable=True),
        sa.Column("amount_kobo", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount_kobo > 0", name="bank_transfer_amount_positive"),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'recipient_unknown', "
            "'pending', 'otp_required', 'unknown', 'success', 'failed', "
            "'reversed', 'manual_review')",
            name="bank_transfer_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["beneficiary_id"], ["beneficiaries.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["split_allocation_id"], ["split_allocations.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider_reference"),
        sa.UniqueConstraint("split_allocation_id"),
    )
    op.create_index(
        op.f("ix_bank_transfers_owner_id"), "bank_transfers", ["owner_id"], unique=False
    )

    connection = op.get_bind()
    allocations = connection.execute(
        sa.text(
            "SELECT a.id AS allocation_id, a.destination_id AS beneficiary_id, "
            "a.amount_kobo, e.owner_id, e.created_at "
            "FROM split_allocations AS a "
            "JOIN split_executions AS e ON e.id = a.execution_id "
            "WHERE a.destination_type = 'beneficiary'"
        )
    ).mappings()
    for allocation in allocations:
        transfer_id = str(uuid4())
        connection.execute(
            sa.text(
                "INSERT INTO bank_transfers "
                "(id, owner_id, split_allocation_id, beneficiary_id, "
                "provider_reference, recipient_code, provider_transfer_code, "
                "amount_kobo, status, created_at, updated_at) "
                "VALUES (:id, :owner_id, :allocation_id, :beneficiary_id, "
                ":reference, NULL, NULL, :amount, 'manual_review', "
                ":created_at, :updated_at)"
            ),
            {
                "id": transfer_id,
                "owner_id": allocation["owner_id"],
                "allocation_id": allocation["allocation_id"],
                "beneficiary_id": allocation["beneficiary_id"],
                "reference": f"paysplit_{allocation['allocation_id']}",
                "amount": allocation["amount_kobo"],
                "created_at": allocation["created_at"],
                "updated_at": allocation["created_at"],
            },
        )


def downgrade() -> None:
    op.drop_index(op.f("ix_bank_transfers_owner_id"), table_name="bank_transfers")
    op.drop_table("bank_transfers")
