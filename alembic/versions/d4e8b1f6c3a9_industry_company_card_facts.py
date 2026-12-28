"""company card facts copied from sourcing

Revision ID: d4e8b1f6c3a9
Revises: c5a9e2f41b88
Create Date: 2026-12-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d4e8b1f6c3a9"
down_revision: str | Sequence[str] | None = "c5a9e2f41b88"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("industry_companies", sa.Column("founded_year", sa.Integer(), nullable=True))
    op.add_column("industry_companies", sa.Column("team_size", sa.Integer(), nullable=True))
    op.add_column("industry_companies", sa.Column("country", sa.Text(), nullable=True))
    op.add_column("industry_companies", sa.Column("charge", sa.Text(), nullable=True))
    op.add_column("industry_companies", sa.Column("charge_url", sa.Text(), nullable=True))
    op.add_column(
        "industry_companies",
        sa.Column("latest_funding", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("industry_companies", "latest_funding")
    op.drop_column("industry_companies", "charge_url")
    op.drop_column("industry_companies", "charge")
    op.drop_column("industry_companies", "country")
    op.drop_column("industry_companies", "team_size")
    op.drop_column("industry_companies", "founded_year")
