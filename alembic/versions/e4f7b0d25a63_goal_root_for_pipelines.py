"""Goal as the root of a pipeline: goals reshaped, pipeline_runs.goal_id,
run kinds validated in code, one default job_seeker goal per profile.

Revision ID: e4f7b0d25a63
Revises: d3e6a9c14f52
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e4f7b0d25a63"
down_revision: Union[str, Sequence[str], None] = "d3e6a9c14f52"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_KINDS = "('company_match', 'outreach_draft', 'career_arc_parse', 'onboarding_lookup')"
OLD_JOURNEYS = "('job_seeker', 'founder', 'explore', 'meet_people')"
GOAL_KINDS = "('company_match', 'outreach_draft')"

_BACKFILL_GOALS = """
INSERT INTO goals (user_id, journey, title, intent, intent_version, status)
SELECT
    p.user_id,
    'job_seeker',
    'Job search',
    jsonb_build_object(
        'target_roles', to_jsonb(p.target_roles),
        'work_preference', to_jsonb(p.work_preference::text[]),
        'regions', to_jsonb(p.regions),
        'excluded_places', to_jsonb(p.excluded_places),
        'location', to_jsonb(p.location),
        'skills', coalesce(p.resume_parsed_json -> 'skills', '[]'::jsonb),
        'work_history', coalesce(p.resume_parsed_json -> 'work_history', '[]'::jsonb),
        'projects', coalesce(p.resume_parsed_json -> 'projects', '[]'::jsonb),
        'education', coalesce(p.resume_parsed_json -> 'education', '[]'::jsonb),
        'summary', p.resume_parsed_json -> 'summary'
    ),
    1,
    'active'
FROM profiles p
"""

_BACKFILL_RUNS = f"""
UPDATE pipeline_runs r
SET goal_id = g.id
FROM goals g
WHERE g.user_id = r.user_id AND g.journey = 'job_seeker' AND r.kind IN {GOAL_KINDS}
"""

_SUPERSEDE_DUPLICATE_ACTIVE = """
UPDATE pipeline_runs SET status = 'failed', error_code = 'superseded', finished_at = now()
WHERE id IN (
    SELECT id FROM (
        SELECT id, row_number() OVER (
            PARTITION BY user_id, goal_id, kind ORDER BY created_at DESC
        ) AS rn
        FROM pipeline_runs
        WHERE goal_id IS NOT NULL AND status IN ('pending', 'running')
    ) ranked WHERE rn > 1
)
"""


def upgrade() -> None:
    op.drop_index("goals_user_id_idx", table_name="goals")
    op.drop_constraint("goals_journey_check", "goals", type_="check")
    op.add_column("goals", sa.Column("title", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "goals",
        sa.Column(
            "intent",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "goals",
        sa.Column("intent_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )
    op.add_column(
        "goals", sa.Column("status", sa.Text(), nullable=False, server_default="active")
    )
    op.execute(
        "UPDATE goals SET title = text, "
        "status = CASE WHEN done THEN 'done' WHEN paused THEN 'paused' ELSE 'active' END"
    )
    op.drop_column("goals", "text")
    op.drop_column("goals", "paused")
    op.drop_column("goals", "done")
    op.alter_column("goals", "title", server_default=None)
    op.create_check_constraint(
        "goals_status_check", "goals", "status in ('active', 'paused', 'done')"
    )
    op.create_index("goals_user_status_idx", "goals", ["user_id", "status"])

    op.drop_constraint("onboarding_drafts_journey_check", "onboarding_drafts", type_="check")

    op.add_column(
        "pipeline_runs",
        sa.Column(
            "goal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("goals.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.drop_constraint("pipeline_runs_kind_check", "pipeline_runs", type_="check")

    op.execute(_BACKFILL_GOALS)
    op.execute(_BACKFILL_RUNS)
    op.execute(_SUPERSEDE_DUPLICATE_ACTIVE)

    op.create_index(
        "pipeline_runs_user_goal_kind_status_idx",
        "pipeline_runs",
        ["user_id", "goal_id", "kind", "status"],
    )
    op.create_index(
        "pipeline_runs_one_active_per_goal_kind",
        "pipeline_runs",
        ["user_id", "goal_id", "kind"],
        unique=True,
        postgresql_where=sa.text("goal_id IS NOT NULL AND status IN ('pending', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("pipeline_runs_one_active_per_goal_kind", table_name="pipeline_runs")
    op.drop_index("pipeline_runs_user_goal_kind_status_idx", table_name="pipeline_runs")
    op.drop_column("pipeline_runs", "goal_id")
    op.execute(f"DELETE FROM pipeline_runs WHERE kind NOT IN {OLD_KINDS}")
    op.create_check_constraint("pipeline_runs_kind_check", "pipeline_runs", f"kind in {OLD_KINDS}")

    op.execute(f"UPDATE onboarding_drafts SET journey = NULL WHERE journey NOT IN {OLD_JOURNEYS}")
    op.create_check_constraint(
        "onboarding_drafts_journey_check",
        "onboarding_drafts",
        f"journey IS NULL OR journey in {OLD_JOURNEYS}",
    )

    op.execute(f"DELETE FROM goals WHERE journey NOT IN {OLD_JOURNEYS}")
    op.drop_index("goals_user_status_idx", table_name="goals")
    op.drop_constraint("goals_status_check", "goals", type_="check")
    op.add_column("goals", sa.Column("text", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "goals", sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(
        "goals", sa.Column("done", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.execute(
        "UPDATE goals SET text = title, paused = (status = 'paused'), done = (status = 'done')"
    )
    op.drop_column("goals", "status")
    op.drop_column("goals", "intent_version")
    op.drop_column("goals", "intent")
    op.drop_column("goals", "title")
    op.alter_column("goals", "text", server_default=None)
    op.create_check_constraint("goals_journey_check", "goals", f"journey in {OLD_JOURNEYS}")
    op.create_index("goals_user_id_idx", "goals", ["user_id"])
