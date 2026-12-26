"""explore industry requests keep the words, area and last search time

Revision ID: 5b9e3d1c7a42
Revises: 449880da1b18
Create Date: 2026-12-22

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "5b9e3d1c7a42"
down_revision: str | Sequence[str] | None = "449880da1b18"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "explore_industry_requests"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("words", sa.Text(), nullable=True))
    op.add_column(TABLE, sa.Column("location", sa.Text(), nullable=True))
    op.add_column(
        TABLE,
        sa.Column(
            "last_asked_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.add_column(TABLE, sa.Column("hidden_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "explore_industry_requests_user_recent_idx", TABLE, ["user_id", "last_asked_at"]
    )


def downgrade() -> None:
    op.drop_index("explore_industry_requests_user_recent_idx", table_name=TABLE)
    for column in ("hidden_at", "last_asked_at", "location", "words"):
        op.drop_column(TABLE, column)
