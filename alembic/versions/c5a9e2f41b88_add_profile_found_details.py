"""profile headline, company and photo, and what "found for you" read.

Revision ID: c5a9e2f41b88
Revises: c5f2a7d81e46
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c5a9e2f41b88"
down_revision: str | None = "c5f2a7d81e46"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_LIST = sa.text("'[]'::jsonb")


def upgrade() -> None:
    op.add_column("profiles", sa.Column("headline", sa.Text(), nullable=True))
    op.add_column("profiles", sa.Column("company", sa.Text(), nullable=True))
    op.add_column("profiles", sa.Column("photo_url", sa.Text(), nullable=True))
    op.create_table(
        "profile_lookups",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("found", postgresql.JSONB(), nullable=False, server_default=_JSON_LIST),
        sa.Column("items", postgresql.JSONB(), nullable=False, server_default=_JSON_LIST),
        sa.Column("dismissed", postgresql.JSONB(), nullable=False, server_default=_JSON_LIST),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["pipeline_runs.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "status in ('pending', 'ready', 'failed')", name="profile_lookups_status_check"
        ),
    )


def downgrade() -> None:
    op.drop_table("profile_lookups")
    op.execute("DELETE FROM pipeline_runs WHERE kind = 'profile_lookup'")
    op.drop_column("profiles", "photo_url")
    op.drop_column("profiles", "company")
    op.drop_column("profiles", "headline")
