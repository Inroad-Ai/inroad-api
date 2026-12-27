"""add what the meet people screens show: the date a person answered, a
meeting's quote and things to remember, and how many people to meet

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


def upgrade() -> None:
    # Old rows stay null: nobody stored when those people answered.
    op.add_column("people", sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("meetings", sa.Column("quote", sa.Text, nullable=True))
    op.add_column(
        "meetings",
        sa.Column(
            "remember", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
    )
    op.add_column(
        "meet_people_preferences",
        sa.Column("people_to_meet", sa.SmallInteger, nullable=False, server_default="5"),
    )


def downgrade() -> None:
    op.drop_column("meet_people_preferences", "people_to_meet")
    op.drop_column("meetings", "remember")
    op.drop_column("meetings", "quote")
    op.drop_column("people", "replied_at")
