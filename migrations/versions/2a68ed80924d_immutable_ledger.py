"""add immutable double-entry ledger

Revision ID: 2a68ed80924d
Revises: 91d49f4b52a7
Create Date: 2026-12-09
"""

from typing import Sequence, Union
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision: str = "2a68ed80924d"
down_revision: Union[str, None] = "91d49f4b52a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _insert_entry(
    connection,
    *,
    journal_id: str,
    account_type: str,
    side: str,
    amount_kobo: int,
    owner_id: str | None,
    resource_id: str | None,
    created_at,
) -> None:
    connection.execute(
        sa.text(
            "INSERT INTO ledger_entries "
            "(id, journal_id, account_type, owner_id, resource_id, side, "
            "amount_kobo, created_at) "
            "VALUES (:id, :journal_id, :account_type, :owner_id, :resource_id, "
            ":side, :amount_kobo, :created_at)"
        ),
        {
            "id": str(uuid4()),
            "journal_id": journal_id,
            "account_type": account_type,
            "owner_id": owner_id,
            "resource_id": resource_id,
            "side": side,
            "amount_kobo": amount_kobo,
            "created_at": created_at,
        },
    )


def _backfill_existing_payments(connection) -> None:
    payments = connection.execute(
        sa.text(
            "SELECT id, owner_id, provider_reference, amount_kobo, created_at "
            "FROM payments"
        )
    ).mappings()
    for payment in payments:
        payin_journal_id = str(uuid4())
        connection.execute(
            sa.text(
                "INSERT INTO ledger_journals (id, reference, kind, created_at) "
                "VALUES (:id, :reference, :kind, :created_at)"
            ),
            {
                "id": payin_journal_id,
                "reference": f"payin:{payment['provider_reference']}",
                "kind": "payin",
                "created_at": payment["created_at"],
            },
        )
        _insert_entry(
            connection,
            journal_id=payin_journal_id,
            account_type="provider_clearing",
            side="debit",
            amount_kobo=payment["amount_kobo"],
            owner_id=None,
            resource_id=None,
            created_at=payment["created_at"],
        )
        _insert_entry(
            connection,
            journal_id=payin_journal_id,
            account_type="payin_unallocated",
            side="credit",
            amount_kobo=payment["amount_kobo"],
            owner_id=payment["owner_id"],
            resource_id=payment["id"],
            created_at=payment["created_at"],
        )

        execution = (
            connection.execute(
                sa.text(
                    "SELECT id, owner_id, allocated_kobo, created_at "
                    "FROM split_executions WHERE payment_id = :payment_id"
                ),
                {"payment_id": payment["id"]},
            )
            .mappings()
            .first()
        )
        if execution is None:
            continue

        allocations = (
            connection.execute(
                sa.text(
                    "SELECT destination_type, destination_id, amount_kobo "
                    "FROM split_allocations WHERE execution_id = :execution_id"
                ),
                {"execution_id": execution["id"]},
            )
            .mappings()
            .all()
        )
        if not allocations:
            continue

        split_journal_id = str(uuid4())
        connection.execute(
            sa.text(
                "INSERT INTO ledger_journals (id, reference, kind, created_at) "
                "VALUES (:id, :reference, :kind, :created_at)"
            ),
            {
                "id": split_journal_id,
                "reference": f"split:{execution['id']}",
                "kind": "split",
                "created_at": execution["created_at"],
            },
        )
        total = sum(row["amount_kobo"] for row in allocations)
        _insert_entry(
            connection,
            journal_id=split_journal_id,
            account_type="payin_unallocated",
            side="debit",
            amount_kobo=total,
            owner_id=execution["owner_id"],
            resource_id=payment["id"],
            created_at=execution["created_at"],
        )
        for allocation in allocations:
            _insert_entry(
                connection,
                journal_id=split_journal_id,
                account_type=(
                    "wallet_balance"
                    if allocation["destination_type"] == "wallet"
                    else "beneficiary_payable"
                ),
                side="credit",
                amount_kobo=allocation["amount_kobo"],
                owner_id=execution["owner_id"],
                resource_id=allocation["destination_id"],
                created_at=execution["created_at"],
            )


def _create_immutability_triggers() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        for table_name in ("ledger_journals", "ledger_entries"):
            for operation in ("UPDATE", "DELETE"):
                op.execute(
                    sa.text(
                        f"CREATE TRIGGER prevent_{table_name}_{operation.lower()} "
                        f"BEFORE {operation} ON {table_name} BEGIN "
                        "SELECT RAISE(ABORT, 'ledger records are immutable'); END"
                    )
                )
    elif dialect == "postgresql":
        op.execute(
            """
            CREATE FUNCTION prevent_ledger_mutation() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'ledger records are immutable';
            END;
            $$ LANGUAGE plpgsql
            """
        )
        for table_name in ("ledger_journals", "ledger_entries"):
            op.execute(
                f"CREATE TRIGGER prevent_{table_name}_mutation "
                f"BEFORE UPDATE OR DELETE ON {table_name} "
                "FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation()"
            )


def upgrade() -> None:
    op.create_table(
        "ledger_journals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("reference", sa.String(length=160), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("reference"),
    )
    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("journal_id", sa.String(length=36), nullable=False),
        sa.Column("account_type", sa.String(length=32), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=True),
        sa.Column("resource_id", sa.String(length=36), nullable=True),
        sa.Column("side", sa.String(length=6), nullable=False),
        sa.Column("amount_kobo", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "account_type IN ('provider_clearing', 'payin_unallocated', "
            "'wallet_balance', 'beneficiary_payable')",
            name="ledger_account_type_valid",
        ),
        sa.CheckConstraint("side IN ('debit', 'credit')", name="ledger_side_valid"),
        sa.CheckConstraint("amount_kobo > 0", name="ledger_amount_positive"),
        sa.ForeignKeyConstraint(
            ["journal_id"], ["ledger_journals.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_ledger_entries_journal_id"),
        "ledger_entries",
        ["journal_id"],
        unique=False,
    )
    _backfill_existing_payments(op.get_bind())
    _create_immutability_triggers()


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        for table_name in ("ledger_journals", "ledger_entries"):
            for operation in ("update", "delete"):
                op.execute(f"DROP TRIGGER prevent_{table_name}_{operation}")
    elif dialect == "postgresql":
        for table_name in ("ledger_journals", "ledger_entries"):
            op.execute(f"DROP TRIGGER prevent_{table_name}_mutation ON {table_name}")
        op.execute("DROP FUNCTION prevent_ledger_mutation()")
    op.drop_index(op.f("ix_ledger_entries_journal_id"), table_name="ledger_entries")
    op.drop_table("ledger_entries")
    op.drop_table("ledger_journals")
