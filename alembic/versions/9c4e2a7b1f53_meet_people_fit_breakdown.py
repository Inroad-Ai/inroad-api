"""meet people: the checks behind a person's fit

Revision ID: 9c4e2a7b1f53
Revises: 7d2b9e4c1a60
Create Date: 2026-12-20 10:00:00.000000

people.fit_breakdown holds the role, field and place checks that make up
fit_score, so the user can see why a person scored what they did. Nullable:
older rows and people from other journeys have none.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "9c4e2a7b1f53"
down_revision: Union[str, Sequence[str], None] = "7d2b9e4c1a60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "people",
        sa.Column("fit_breakdown", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("people", "fit_breakdown")
