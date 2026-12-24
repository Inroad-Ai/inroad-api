"""add scheduled send state

Revision ID: c4a9e7b2d130
Revises: e5a2c7b91d04
Create Date: 2026-12-21 16:00:00.000000

The database is the queue for scheduled emails: send_claimed_at marks one a
worker is sending, so it is never sent twice, and send_error keeps why one did
not go, so the person can be told.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a9e7b2d130"
down_revision: str | Sequence[str] | None = "e5a2c7b91d04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("outreach_drafts", sa.Column("send_error", sa.Text(), nullable=True))
    op.add_column(
        "outreach_drafts", sa.Column("send_claimed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        "outreach_drafts_waiting_idx",
        "outreach_drafts",
        ["scheduled_for"],
        postgresql_where=sa.text("scheduled_for IS NOT NULL AND sent_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("outreach_drafts_waiting_idx", table_name="outreach_drafts")
    op.drop_column("outreach_drafts", "send_claimed_at")
    op.drop_column("outreach_drafts", "send_error")
