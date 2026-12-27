"""add the user's answers to the guesses made about them

Revision ID: d7b3f09a4c18
Revises: c4a81e5f2b97
Create Date: 2026-12-27 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d7b3f09a4c18"
down_revision: str | Sequence[str] | None = "c4a81e5f2b97"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A constant default: safe on a filled table, nothing is rewritten.
    op.add_column(
        "user_settings",
        sa.Column(
            "guess_answers", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
    )


def downgrade() -> None:
    op.drop_column("user_settings", "guess_answers")
