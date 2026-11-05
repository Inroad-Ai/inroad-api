"""add match ratings

A user's good fit / not for me verdicts on companies and their roles, and
the ledger of what inroad-intelligence learned from them.

Revision ID: e7c1a4b9d2f5
Revises: d4f2a7b9c813
Create Date: 2026-11-05 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.models.base import in_list
from app.models.match_rating import LEVEL_VALUES, REASON_VALUES, VERDICT_VALUES

revision: str = "e7c1a4b9d2f5"
down_revision: Union[str, Sequence[str], None] = "d4f2a7b9c813"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    empty = sa.text("'{}'")
    op.create_table(
        "match_ratings",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("company_id", sa.UUID(), nullable=False),
        sa.Column("role_key", sa.Text(), server_default="", nullable=False),
        sa.Column("role_title", sa.Text(), nullable=True),
        sa.Column("role_url", sa.Text(), nullable=True),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("reasons", postgresql.ARRAY(sa.Text()), server_default=empty, nullable=False),
        sa.Column("family", sa.Text(), nullable=True),
        sa.Column("skills", postgresql.ARRAY(sa.Text()), server_default=empty, nullable=False),
        sa.Column("country", sa.Text(), nullable=True),
        sa.Column("workplace", sa.Text(), nullable=True),
        sa.Column("level", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "company_id", "role_key", name="match_ratings_user_role_key"),
        sa.CheckConstraint(in_list("verdict", VERDICT_VALUES), name="match_ratings_verdict_check"),
        sa.CheckConstraint(
            f"level is null or {in_list('level', LEVEL_VALUES)}", name="match_ratings_level_check"
        ),
        sa.CheckConstraint(
            "reasons <@ array[" + ", ".join(f"'{r}'" for r in REASON_VALUES) + "]::text[]",
            name="match_ratings_reasons_check",
        ),
    )
    op.create_table(
        "rating_syncs",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("ratings_hash", sa.Text(), nullable=False),
        sa.Column("preferences", postgresql.JSONB(), nullable=False),
        sa.Column(
            "synced_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    op.drop_table("rating_syncs")
    op.drop_table("match_ratings")
