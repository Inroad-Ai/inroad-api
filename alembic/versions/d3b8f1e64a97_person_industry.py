"""keep the industry of a person's organization

Read, with a missing location, from the words their pages gave. described_at
says it was read, so a person whose pages say neither is not read again.

Revision ID: d3b8f1e64a97
Revises: a6e3c9f18d52
Create Date: 2026-12-31 17:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d3b8f1e64a97"
down_revision: str | Sequence[str] | None = "a6e3c9f18d52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("people", sa.Column("industry", sa.Text(), nullable=True))
    op.add_column("people", sa.Column("described_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("people", "described_at")
    op.drop_column("people", "industry")
