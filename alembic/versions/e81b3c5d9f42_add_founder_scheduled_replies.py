"""add the answers a founder asked to have sent later

Revision ID: e81b3c5d9f42
Revises: c4f7a9e2d813
Create Date: 2026-12-28 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e81b3c5d9f42"
down_revision: str | Sequence[str] | None = "c4f7a9e2d813"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _owned(column: str, table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint([column], [f"{table}.id"], ondelete="CASCADE")


def _time(name: str, *, now: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if now else None,
        nullable=not now,
    )


def upgrade() -> None:
    op.create_table(
        "founder_scheduled_replies",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("goal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("person_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("allow_risky", sa.Boolean(), nullable=False),
        _time("scheduled_for"),
        _time("claimed_at"),
        sa.Column("send_error", sa.Text(), nullable=True),
        _time("created_at", now=True),
        _time("updated_at", now=True),
        sa.PrimaryKeyConstraint("id"),
        _owned("user_id", "users"),
        _owned("goal_id", "goals"),
        _owned("person_id", "people"),
        sa.UniqueConstraint("person_id", name="founder_scheduled_replies_person_key"),
    )
    op.create_index(
        "founder_scheduled_replies_user_goal_idx",
        "founder_scheduled_replies",
        ["user_id", "goal_id"],
    )
    op.create_index(
        "founder_scheduled_replies_due_idx", "founder_scheduled_replies", ["scheduled_for"]
    )


def downgrade() -> None:
    op.drop_table("founder_scheduled_replies")
