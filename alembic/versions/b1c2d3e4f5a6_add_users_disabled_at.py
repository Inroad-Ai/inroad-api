"""add disabled timestamp to users

Revision ID: b1c2d3e4f5a6
Revises: a8c7d6e5f4b3
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b1c2d3e4f5a6"
down_revision: str | Sequence[str] | None = "a8c7d6e5f4b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_users_disabled_at", "users", ["disabled_at"])


def downgrade() -> None:
    op.drop_index("ix_users_disabled_at", table_name="users")
    op.drop_column("users", "disabled_at")
