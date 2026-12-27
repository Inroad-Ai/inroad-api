"""add what the meet people screens show: dates and pauses on a person, what a
meeting left behind, saved answers, near misses, the writing tone and how many
people to meet

Revision ID: c4a81e5f2b97
Revises: 9d3f6b1a7c52
Create Date: 2026-12-27 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c4a81e5f2b97"
down_revision: str | Sequence[str] | None = "9d3f6b1a7c52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json_list(name: str) -> sa.Column:
    return sa.Column(name, postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"))


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _owner(name: str, table: str, *, unique: bool = False) -> sa.Column:
    return sa.Column(
        name,
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey(f"{table}.id", ondelete="CASCADE"),
        nullable=False,
        unique=unique,
    )


def upgrade() -> None:
    # Old rows stay null: nobody stored when those people answered.
    op.add_column("people", sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("people", sa.Column("not_now_since", sa.DateTime(timezone=True), nullable=True))
    op.add_column("people", sa.Column("not_now_until", sa.Date, nullable=True))
    op.add_column("meetings", sa.Column("quote", sa.Text, nullable=True))
    op.add_column("meetings", _json_list("remember"))
    op.add_column(
        "meet_people_preferences",
        sa.Column("people_to_meet", sa.SmallInteger, nullable=False, server_default="5"),
    )
    op.add_column("meet_people_results", _json_list("just_missed"))
    op.add_column(
        "user_settings",
        sa.Column("writing_tone", sa.Text, nullable=False, server_default="like_me"),
    )
    op.create_table(
        "meet_answers",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        _owner("user_id", "users"),
        _owner("person_id", "people", unique=True),
        sa.Column("their_text", sa.Text, nullable=False),
        _stamp("received_at"),
        sa.Column("draft", sa.Text, nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
    )
    op.create_index("meet_answers_user_idx", "meet_answers", ["user_id"])


def downgrade() -> None:
    op.drop_table("meet_answers")
    op.drop_column("user_settings", "writing_tone")
    op.drop_column("meet_people_results", "just_missed")
    op.drop_column("meet_people_preferences", "people_to_meet")
    op.drop_column("meetings", "remember")
    op.drop_column("meetings", "quote")
    op.drop_column("people", "not_now_until")
    op.drop_column("people", "not_now_since")
    op.drop_column("people", "replied_at")
