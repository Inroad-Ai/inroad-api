"""add why a customer said no, and the answers sent from Introlee

Revision ID: c4f7a9e2d813
Revises: 9a1f4c7e2b58
Create Date: 2026-12-28 14:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4f7a9e2d813"
down_revision: str | Sequence[str] | None = "9a1f4c7e2b58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _owned(column: str, table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint([column], [f"{table}.id"], ondelete="CASCADE")


def upgrade() -> None:
    op.add_column("founder_deals", sa.Column("lost_reason", sa.Text(), nullable=True))
    op.create_table(
        "founder_sent_replies",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("goal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("person_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("body_hash", sa.Text(), nullable=False),
        sa.Column("gmail_thread_id", sa.Text(), nullable=True),
        sa.Column("gmail_message_id", sa.Text(), nullable=True),
        sa.Column(
            "sent_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        _owned("user_id", "users"),
        _owned("goal_id", "goals"),
        _owned("person_id", "people"),
        sa.UniqueConstraint("person_id", "body_hash", name="founder_sent_replies_person_body_key"),
    )
    op.create_index(
        "founder_sent_replies_user_goal_idx", "founder_sent_replies", ["user_id", "goal_id"]
    )


def downgrade() -> None:
    op.drop_table("founder_sent_replies")
    op.drop_column("founder_deals", "lost_reason")
