"""add match_facts to companies

Place, workplace, salary and the one gap of a matched job, so the jobs list can
show and filter them. Rows saved before this fill in on the next rescore.

Revision ID: c5f2a7d81e46
Revises: a3d81c5e9f27
Create Date: 2026-12-28 10:40:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "c5f2a7d81e46"
down_revision: Union[str, Sequence[str], None] = "a3d81c5e9f27"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "companies",
        sa.Column("match_facts", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("companies", "match_facts")
