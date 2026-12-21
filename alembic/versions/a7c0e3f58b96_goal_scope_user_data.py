"""goal_id on every goal-scoped table, pipeline_runs.subject.

Revision ID: a7c0e3f58b96
Revises: f6a9d2c47e85
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7c0e3f58b96"
down_revision: Union[str, Sequence[str], None] = "f6a9d2c47e85"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (table, how to find the goal for an existing row)
_VIA_COMPANY = "company_id"
_VIA_PERSON = "person_id"

_ENSURE_GOALS = """
INSERT INTO goals (user_id, journey, title, intent, intent_version, status)
SELECT DISTINCT u.user_id, 'job_seeker', 'Job search', '{}'::jsonb, 1, 'active'
FROM (
    SELECT user_id FROM companies
    UNION SELECT user_id FROM notifications
    UNION SELECT user_id FROM pipeline_runs WHERE kind = 'outreach_draft'
) u
WHERE NOT EXISTS (
    SELECT 1 FROM goals g WHERE g.user_id = u.user_id AND g.journey = 'job_seeker'
)
"""

_DEFAULT_GOAL = """
(SELECT g.id FROM goals g
 WHERE g.user_id = {t}.user_id AND g.journey = 'job_seeker'
 ORDER BY g.created_at LIMIT 1)
"""


def _add_goal_column(table: str) -> None:
    op.add_column(
        table,
        sa.Column("goal_id", postgresql.UUID(as_uuid=True), nullable=True),
    )


def _finish_goal_column(table: str) -> None:
    op.alter_column(table, "goal_id", nullable=False)
    op.create_foreign_key(
        f"{table}_goal_id_fkey", table, "goals", ["goal_id"], ["id"], ondelete="CASCADE"
    )
    op.create_index(f"{table}_user_goal_idx", table, ["user_id", "goal_id"])


def upgrade() -> None:
    op.execute(_ENSURE_GOALS)

    for table in (
        "companies",
        "people",
        "outreach_drafts",
        "person_outcomes",
        "match_ratings",
        "today_item_states",
        "notifications",
        "research_runs",
    ):
        _add_goal_column(table)

    op.execute(f"UPDATE companies SET goal_id = {_DEFAULT_GOAL.format(t='companies')}")
    op.execute(f"UPDATE notifications SET goal_id = {_DEFAULT_GOAL.format(t='notifications')}")
    for table in ("people", "match_ratings", "today_item_states", "research_runs"):
        op.execute(
            f"UPDATE {table} t SET goal_id = c.goal_id FROM companies c "
            "WHERE c.id = t.company_id AND c.user_id = t.user_id"
        )
    for table in ("outreach_drafts", "person_outcomes"):
        op.execute(
            f"UPDATE {table} t SET goal_id = p.goal_id FROM people p "
            "WHERE p.id = t.person_id AND p.user_id = t.user_id"
        )

    for table in (
        "companies",
        "people",
        "outreach_drafts",
        "person_outcomes",
        "match_ratings",
        "today_item_states",
        "notifications",
        "research_runs",
    ):
        _finish_goal_column(table)

    op.drop_constraint("companies_user_domain_key", "companies", type_="unique")
    op.create_unique_constraint(
        "companies_user_goal_domain_key", "companies", ["user_id", "goal_id", "domain"]
    )
    op.drop_constraint("match_ratings_user_role_key", "match_ratings", type_="unique")
    op.create_unique_constraint(
        "match_ratings_user_goal_role_key",
        "match_ratings",
        ["user_id", "goal_id", "company_id", "role_key"],
    )
    op.drop_constraint(
        "today_item_states_user_company_kind_key", "today_item_states", type_="unique"
    )
    op.create_unique_constraint(
        "today_item_states_user_goal_company_kind_key",
        "today_item_states",
        ["user_id", "goal_id", "company_id", "kind"],
    )
    op.drop_constraint("notifications_user_match_key", "notifications", type_="unique")
    op.create_unique_constraint(
        "notifications_user_goal_match_key", "notifications", ["user_id", "goal_id", "match_id"]
    )

    op.add_column(
        "pipeline_runs",
        sa.Column("subject", sa.Text(), nullable=False, server_default=""),
    )
    op.execute(
        "UPDATE pipeline_runs r SET goal_id = p.goal_id, "
        "subject = (r.params ->> 'person_id') || ':' || coalesce(r.params ->> 'sequence_index', '0') "
        "FROM people p "
        "WHERE r.kind = 'outreach_draft' AND r.user_id = p.user_id "
        "AND p.id::text = r.params ->> 'person_id'"
    )
    op.drop_index("pipeline_runs_one_active_per_goal_kind", table_name="pipeline_runs")
    op.create_index(
        "pipeline_runs_one_active_per_goal_kind",
        "pipeline_runs",
        ["user_id", "goal_id", "kind", "subject"],
        unique=True,
        postgresql_where=sa.text("goal_id IS NOT NULL AND status IN ('pending', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("pipeline_runs_one_active_per_goal_kind", table_name="pipeline_runs")
    op.execute("UPDATE pipeline_runs SET goal_id = NULL WHERE kind = 'outreach_draft'")
    op.drop_column("pipeline_runs", "subject")
    op.create_index(
        "pipeline_runs_one_active_per_goal_kind",
        "pipeline_runs",
        ["user_id", "goal_id", "kind"],
        unique=True,
        postgresql_where=sa.text("goal_id IS NOT NULL AND status IN ('pending', 'running')"),
    )

    op.drop_constraint("notifications_user_goal_match_key", "notifications", type_="unique")
    op.create_unique_constraint(
        "notifications_user_match_key", "notifications", ["user_id", "match_id"]
    )
    op.drop_constraint(
        "today_item_states_user_goal_company_kind_key", "today_item_states", type_="unique"
    )
    op.create_unique_constraint(
        "today_item_states_user_company_kind_key",
        "today_item_states",
        ["user_id", "company_id", "kind"],
    )
    op.drop_constraint("match_ratings_user_goal_role_key", "match_ratings", type_="unique")
    op.create_unique_constraint(
        "match_ratings_user_role_key", "match_ratings", ["user_id", "company_id", "role_key"]
    )
    op.drop_constraint("companies_user_goal_domain_key", "companies", type_="unique")
    op.create_unique_constraint(
        "companies_user_domain_key", "companies", ["user_id", "domain"]
    )

    for table in (
        "research_runs",
        "notifications",
        "today_item_states",
        "match_ratings",
        "person_outcomes",
        "outreach_drafts",
        "people",
        "companies",
    ):
        op.drop_index(f"{table}_user_goal_idx", table_name=table)
        op.drop_constraint(f"{table}_goal_id_fkey", table, type_="foreignkey")
        op.drop_column(table, "goal_id")
