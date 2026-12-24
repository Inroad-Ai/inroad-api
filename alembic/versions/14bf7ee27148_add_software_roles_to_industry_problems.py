"""add software roles to industry problems

Revision ID: 14bf7ee27148
Revises: c7f1a9b3e5d8
Create Date: 2026-12-19 11:40:23.575925

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "14bf7ee27148"
down_revision: str | Sequence[str] | None = "c7f1a9b3e5d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "industry_problems",
        sa.Column(
            "software_roles",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("industry_problems", "software_roles")
