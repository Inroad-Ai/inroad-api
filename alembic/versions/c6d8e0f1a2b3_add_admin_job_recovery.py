"""add bounded recovery state to admin lifecycle jobs

Revision ID: c6d8e0f1a2b3
Revises: a5c7e9d1b2f4
"""

import sqlalchemy as sa

from alembic import op

revision = "c6d8e0f1a2b3"
down_revision = "a5c7e9d1b2f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "admin_jobs",
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("admin_jobs", sa.Column("next_attempt_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("admin_jobs", "next_attempt_at")
    op.drop_column("admin_jobs", "attempt_count")
