"""profile name matches

Pages found by searching for a person's name, waiting for their yes or no.

Revision ID: b8d3f5a17c42
Revises: e7a2c9d4b6f1
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b8d3f5a17c42"
down_revision: str | Sequence[str] | None = "e7a2c9d4b6f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "profile_name_matches",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("url_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default=sa.text("'suggested'"), nullable=False),
        sa.Column(
            "found_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "kind in ('linkedin', 'github', 'x', 'page')", name="profile_name_matches_kind_check"
        ),
        sa.CheckConstraint(
            "status in ('suggested', 'confirmed', 'refused')",
            name="profile_name_matches_status_check",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "url_key", name="profile_name_matches_user_url_key"),
    )
    op.create_index(
        "profile_name_matches_waiting_idx",
        "profile_name_matches",
        ["found_at"],
        postgresql_where=sa.text("status = 'suggested'"),
    )


def downgrade() -> None:
    op.drop_table("profile_name_matches")
