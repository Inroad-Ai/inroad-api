"""add opportunity alerts

The opt-in flag on user_settings, notifications copied in from
inroad-intelligence's matches, the ledger of profile snapshots sent there,
and the cursor into its match feed.

Revision ID: 8c2f6d4b1e57
Revises: 6a9c3d7e2f10
Create Date: 2026-10-26 18:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.models.base import in_list
from app.models.notification import MATCH_KIND_VALUES

revision: str = "8c2f6d4b1e57"
down_revision: Union[str, Sequence[str], None] = "6a9c3d7e2f10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "user_settings",
        sa.Column(
            "opportunity_alerts_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.create_table(
        "notifications",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("match_id", sa.UUID(), nullable=False),
        sa.Column("signal_id", sa.UUID(), nullable=False),
        sa.Column("domain", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("signal_type", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column("event_start", sa.Date(), nullable=True),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column(
            "reasons", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("researched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("feedback_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("feedback_synced_version", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "match_id", name="notifications_user_match_key"),
        sa.CheckConstraint(in_list("kind", MATCH_KIND_VALUES), name="notifications_kind_check"),
    )
    op.create_index(
        "notifications_user_created_idx",
        "notifications",
        ["user_id", "created_at", "id"],
    )
    op.create_index(
        "notifications_feedback_pending_idx",
        "notifications",
        ["id"],
        postgresql_where=sa.text("feedback_version > feedback_synced_version"),
    )
    op.create_table(
        "opportunity_snapshots",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_hash", sa.Text(), nullable=False),
        sa.Column(
            "pushed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "sync_cursors",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("cursor", sa.Text(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("name"),
    )


def downgrade() -> None:
    op.drop_table("sync_cursors")
    op.drop_table("opportunity_snapshots")
    op.drop_index("notifications_feedback_pending_idx", table_name="notifications")
    op.drop_index("notifications_user_created_idx", table_name="notifications")
    op.drop_table("notifications")
    op.drop_column("user_settings", "opportunity_alerts_enabled")
