"""meet people: common ground, open to talk, rank, meetings, preferences and writing rules

Revision ID: 9d3f6b1a7c52
Revises: 7c2e9a4f1d38
Create Date: 2026-12-27

Only adds: nullable columns, two new tables, and a column with a default, so
rows that already exist stay valid.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "9d3f6b1a7c52"
down_revision = "7c2e9a4f1d38"
branch_labels = None
depends_on = None


def _id() -> sa.Column:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def _owner(name: str, table: str, **kwargs) -> sa.Column:
    return sa.Column(
        name,
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey(f"{table}.id", ondelete="CASCADE"),
        nullable=False,
        **kwargs,
    )


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _json_list(name: str) -> sa.Column:
    return sa.Column(name, postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"))


def upgrade() -> None:
    op.add_column("people", sa.Column("common_ground", postgresql.JSONB, nullable=True))
    op.add_column("people", sa.Column("open_to_talk", postgresql.JSONB, nullable=True))
    op.add_column("people", sa.Column("rank_score", sa.SmallInteger, nullable=True))
    op.add_column("user_settings", _json_list("writing_rules"))
    op.create_table(
        "meetings",
        _id(),
        _owner("user_id", "users"),
        _owner("goal_id", "goals"),
        _owner("person_id", "people", unique=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_minutes", sa.SmallInteger, nullable=False, server_default="30"),
        sa.Column("place", sa.Text, nullable=True),
        sa.Column("link", sa.Text, nullable=True),
        sa.Column("status", sa.Text, nullable=False, server_default="planned"),
        sa.Column("prep", postgresql.JSONB, nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
        _json_list("promises"),
        sa.Column("next_step", sa.Text, nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.CheckConstraint("status in ('planned', 'done')", name="meetings_status_check"),
    )
    op.create_index("meetings_user_goal_idx", "meetings", ["user_id", "goal_id"])
    op.create_table(
        "meet_people_preferences",
        _id(),
        _owner("user_id", "users"),
        _owner("goal_id", "goals", unique=True),
        sa.Column(
            "weights", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        _json_list("leave_out_titles"),
        sa.Column("introduction", postgresql.JSONB, nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
    )
    op.create_index("meet_people_preferences_user_idx", "meet_people_preferences", ["user_id"])


def downgrade() -> None:
    op.drop_table("meet_people_preferences")
    op.drop_table("meetings")
    op.drop_column("user_settings", "writing_rules")
    op.drop_column("people", "rank_score")
    op.drop_column("people", "open_to_talk")
    op.drop_column("people", "common_ground")
