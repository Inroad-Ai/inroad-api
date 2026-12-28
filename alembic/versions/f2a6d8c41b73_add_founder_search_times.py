"""add the days and hour a founder's repeat search runs

Revision ID: f2a6d8c41b73
Revises: b1e7c3a95d24
Create Date: 2026-12-28 23:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "f2a6d8c41b73"
down_revision: str | Sequence[str] | None = "b1e7c3a95d24"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "founder_search_settings"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("run_hour", sa.SmallInteger(), nullable=True))
    op.add_column(_TABLE, sa.Column("run_days", postgresql.ARRAY(sa.SmallInteger()), nullable=True))
    op.add_column(_TABLE, sa.Column("run_zone", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column(_TABLE, "run_zone")
    op.drop_column(_TABLE, "run_days")
    op.drop_column(_TABLE, "run_hour")
