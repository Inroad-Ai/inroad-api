"""add the founder's email choices and what was sent

Revision ID: a9d4c2f17b30
Revises: e81b3c5d9f42
Create Date: 2026-12-28 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a9d4c2f17b30"
down_revision: str | Sequence[str] | None = "e81b3c5d9f42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for name in ("weekends", "weekly_report"):
        op.add_column(
            "founder_notice_states",
            sa.Column(name, sa.Boolean(), server_default=sa.text("false"), nullable=False),
        )
    op.create_table(
        "founder_sent_emails",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("goal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column(
            "sent_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["goal_id"], ["goals.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "goal_id", "kind", "key", name="founder_sent_emails_key"),
    )
    op.create_index(
        "founder_sent_emails_user_goal_idx",
        "founder_sent_emails",
        ["user_id", "goal_id", "sent_at"],
    )


def downgrade() -> None:
    op.drop_table("founder_sent_emails")
    op.drop_column("founder_notice_states", "weekly_report")
    op.drop_column("founder_notice_states", "weekends")
