"""pipeline_runs.enqueued_at: a pending run with no value is waiting for a
free slot under the per-user concurrency cap.

Revision ID: f6a9d2c47e85
Revises: e4f7b0d25a63
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6a9d2c47e85"
down_revision: Union[str, Sequence[str], None] = "e4f7b0d25a63"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "pipeline_runs", sa.Column("enqueued_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute("UPDATE pipeline_runs SET enqueued_at = created_at")
    op.create_index(
        "pipeline_runs_waiting_idx",
        "pipeline_runs",
        ["created_at"],
        postgresql_where=sa.text(
            "status = 'pending' AND enqueued_at IS NULL AND goal_id IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("pipeline_runs_waiting_idx", table_name="pipeline_runs")
    op.drop_column("pipeline_runs", "enqueued_at")
