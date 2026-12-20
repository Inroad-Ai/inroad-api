"""add profile stated years

Revision ID: f98473ff51f0
Revises: a3c8e1f2b4d6
Create Date: 2026-12-19 15:10:03.388493

Years of experience a person typed in answer to a readiness question. It is
read only when there is no dated job to work the years out from, and aged
from stated_years_at so an answer given a year ago counts a year more.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f98473ff51f0"
down_revision: Union[str, Sequence[str], None] = "a3c8e1f2b4d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("profiles", sa.Column("stated_years", sa.Float(), nullable=True))
    op.add_column(
        "profiles",
        sa.Column("stated_years_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("profiles", "stated_years_at")
    op.drop_column("profiles", "stated_years")
