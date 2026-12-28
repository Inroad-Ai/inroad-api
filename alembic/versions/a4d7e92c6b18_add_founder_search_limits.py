"""add the daily limit, idle pause and second Monday look to a repeat search

Revision ID: a4d7e92c6b18
Revises: f2a6d8c41b73
Create Date: 2026-12-28 23:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a4d7e92c6b18"
down_revision: str | Sequence[str] | None = "f2a6d8c41b73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "founder_search_settings"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("daily_limit", sa.SmallInteger(), nullable=True))
    op.add_column(
        _TABLE,
        sa.Column("pause_when_idle", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        _TABLE,
        sa.Column("monday_twice", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "monday_twice")
    op.drop_column(_TABLE, "pause_when_idle")
    op.drop_column(_TABLE, "daily_limit")
