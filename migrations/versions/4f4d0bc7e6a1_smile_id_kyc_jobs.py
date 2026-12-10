"""track Smile ID verification jobs

Revision ID: 4f4d0bc7e6a1
Revises: 0f83a3561da2
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4f4d0bc7e6a1"
down_revision: str | None = "8d832a2f6d79"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "kyc_records",
        sa.Column("provider_job_id", sa.String(length=100), nullable=True),
    )
    op.create_index(
        "uq_kyc_records_provider_job_id",
        "kyc_records",
        ["provider_job_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_kyc_records_provider_job_id", table_name="kyc_records")
    op.drop_column("kyc_records", "provider_job_id")
