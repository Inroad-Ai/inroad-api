"""onboarding_drafts and goals, both keyed by user_id from the start.

Revision ID: d3e6a9c14f52
Revises: c2d5f8b03e41
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d3e6a9c14f52"
down_revision: Union[str, Sequence[str], None] = "c2d5f8b03e41"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JOURNEYS = "('job_seeker', 'founder', 'explore', 'meet_people')"


def upgrade() -> None:
    op.create_table(
        "onboarding_drafts",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("lookup_status", sa.Text(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column(
            "found", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "draft", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("step", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("about", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("goal", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("journey", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["pipeline_runs.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "lookup_status in ('pending', 'found', 'thin', 'nothing', 'failed')",
            name="onboarding_drafts_lookup_status_check",
        ),
        sa.CheckConstraint(
            f"journey IS NULL OR journey in {JOURNEYS}", name="onboarding_drafts_journey_check"
        ),
    )
    op.create_table(
        "goals",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("journey", sa.Text(), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("done", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.CheckConstraint(f"journey in {JOURNEYS}", name="goals_journey_check"),
    )
    op.create_index("goals_user_id_idx", "goals", ["user_id"])


def downgrade() -> None:
    op.drop_index("goals_user_id_idx", table_name="goals")
    op.drop_table("goals")
    op.drop_table("onboarding_drafts")
