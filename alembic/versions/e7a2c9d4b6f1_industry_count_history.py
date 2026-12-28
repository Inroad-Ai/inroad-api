"""industry count history

Revision ID: e7a2c9d4b6f1
Revises: d4e8b1f6c3a9
Create Date: 2026-12-28

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e7a2c9d4b6f1"
down_revision: str | Sequence[str] | None = "d4e8b1f6c3a9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "industry_count_history",
        sa.Column("industry_slug", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("read_on", sa.Date(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("companies", sa.Integer(), nullable=False),
        sa.Column("funding_rounds_12m", sa.Integer(), nullable=True),
        sa.Column("hiring_posts_90d", sa.Integer(), nullable=True),
        sa.Column("known_year", sa.Integer(), nullable=False),
        sa.Column("started_recent", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["industry_slug"], ["industries.slug"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("industry_slug", "version"),
    )


def downgrade() -> None:
    op.drop_table("industry_count_history")
