"""explore industry requests remember when a failed build was asked again

Revision ID: 7c2e9a4f1d38
Revises: 5b0fac4adbcd
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "7c2e9a4f1d38"
down_revision: str | Sequence[str] | None = "5b0fac4adbcd"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "explore_industry_requests"


def upgrade() -> None:
    op.add_column(
        TABLE,
        sa.Column("retries", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(TABLE, sa.Column("retried_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column(TABLE, "retried_at")
    op.drop_column(TABLE, "retries")
