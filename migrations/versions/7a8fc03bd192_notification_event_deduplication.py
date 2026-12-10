"""deduplicate transactional notification emails

Revision ID: 7a8fc03bd192
Revises: 6a2cd1f48e31
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7a8fc03bd192"
down_revision: str | None = "6a2cd1f48e31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "email_outbox",
        sa.Column("event_key", sa.String(length=160), nullable=True),
    )
    op.create_index(
        "uq_email_outbox_event_key",
        "email_outbox",
        ["event_key"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_email_outbox_event_key", table_name="email_outbox")
    op.drop_column("email_outbox", "event_key")
