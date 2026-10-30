"""add indexes required by Phase 2 administrator statistics

Revision ID: e2b4c6d8f0a1
Revises: c6a1d4e9f0b2
Create Date: 2026-10-30 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "e2b4c6d8f0a1"
down_revision: str | Sequence[str] | None = "c6a1d4e9f0b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_users_created_at", "users", ["created_at"])
    op.create_index("ix_research_runs_created_at", "research_runs", ["created_at"])
    op.create_index("ix_pipeline_runs_finished_at", "pipeline_runs", ["finished_at"])
    op.create_index("ix_outreach_drafts_sent_at", "outreach_drafts", ["sent_at"])


def downgrade() -> None:
    op.drop_index("ix_outreach_drafts_sent_at", table_name="outreach_drafts")
    op.drop_index("ix_pipeline_runs_finished_at", table_name="pipeline_runs")
    op.drop_index("ix_research_runs_created_at", table_name="research_runs")
    op.drop_index("ix_users_created_at", table_name="users")
