"""add founder_writing

Revision ID: 6f1d3a9c2b84
Revises: 4b1d9e62c7a3
Create Date: 2026-12-28 00:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "6f1d3a9c2b84"
down_revision: str | None = "4b1d9e62c7a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "founder_writing",
        sa.Column("goal_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "rules", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("tone", sa.Text(), nullable=False, server_default="like_me"),
        sa.Column("never_friday", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(["goal_id"], ["goals.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.CheckConstraint(
            "tone IN ('like_me', 'friendly', 'direct', 'formal')", name="founder_writing_tone_check"
        ),
    )


def downgrade() -> None:
    op.drop_table("founder_writing")
