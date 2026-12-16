"""meet people: people without a company, their sources, run results

Revision ID: 7d2b9e4c1a60
Revises: 64610980ff6a
Create Date: 2026-12-16 20:00:00.000000

A meet people search finds people an event page or an article names, who may
have no company in this goal. people.company_id becomes nullable for them,
with their organization kept as text. person_sources holds the pages that
name each person; meet_people_results one row per run.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "7d2b9e4c1a60"
down_revision: Union[str, Sequence[str], None] = "64610980ff6a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD_ROLES = "'founder', 'co_founder', 'executive', 'hr', 'recruiter', 'employee'"


def upgrade() -> None:
    op.alter_column("people", "company_id", existing_type=sa.UUID(), nullable=True)
    op.drop_constraint("people_role_category_check", "people", type_="check")
    op.create_check_constraint(
        "people_role_category_check", "people", f"role_category in ({_OLD_ROLES}, 'other')"
    )
    op.add_column("people", sa.Column("org_name", sa.Text(), nullable=True))
    op.add_column("people", sa.Column("org_domain", sa.Text(), nullable=True))
    op.add_column("people", sa.Column("headline", sa.Text(), nullable=True))
    op.add_column("people", sa.Column("location", sa.Text(), nullable=True))
    op.add_column("people", sa.Column("links", postgresql.JSONB(), nullable=True))
    op.add_column("people", sa.Column("found_by", postgresql.ARRAY(sa.Text()), nullable=True))
    op.add_column("people", sa.Column("fit_score", sa.SmallInteger(), nullable=True))
    op.add_column("people", sa.Column("why", sa.Text(), nullable=True))
    op.add_column(
        "people",
        sa.Column(
            "run_id",
            sa.UUID(),
            sa.ForeignKey("pipeline_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "people_goal_dedup_no_company_key",
        "people",
        ["goal_id", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("company_id IS NULL"),
    )

    op.create_table(
        "person_sources",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("person_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["person_id"], ["people.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("person_id", "url", name="person_sources_person_url_key"),
    )
    op.create_index("person_sources_user_person_idx", "person_sources", ["user_id", "person_id"])

    op.create_table(
        "meet_people_results",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("goal_id", sa.UUID(), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("plan", postgresql.JSONB(), nullable=True),
        sa.Column("counts", postgresql.JSONB(), nullable=False),
        sa.Column("notes", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["goal_id"], ["goals.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["pipeline_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", name="meet_people_results_run_id_key"),
    )
    op.create_index("meet_people_results_user_goal_idx", "meet_people_results", ["user_id", "goal_id"])


def downgrade() -> None:
    op.drop_index("meet_people_results_user_goal_idx", table_name="meet_people_results")
    op.drop_table("meet_people_results")
    op.drop_index("person_sources_user_person_idx", table_name="person_sources")
    op.drop_table("person_sources")
    # People without a company cannot exist before this revision.
    op.execute("DELETE FROM people WHERE company_id IS NULL OR role_category = 'other'")
    op.drop_index("people_goal_dedup_no_company_key", table_name="people")
    for column in (
        "run_id",
        "why",
        "fit_score",
        "found_by",
        "links",
        "location",
        "headline",
        "org_domain",
        "org_name",
    ):
        op.drop_column("people", column)
    op.drop_constraint("people_role_category_check", "people", type_="check")
    op.create_check_constraint(
        "people_role_category_check", "people", f"role_category in ({_OLD_ROLES})"
    )
    op.alter_column("people", "company_id", existing_type=sa.UUID(), nullable=False)
