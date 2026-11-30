"""add profile excluded_places

Revision ID: a4d9e2c7f1b3
Revises: e7c1a4b9d2f5
Create Date: 2026-11-07 13:00:00.000000

Countries and regions whose roles a person never wants shown.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a4d9e2c7f1b3"
down_revision: Union[str, Sequence[str], None] = "e7c1a4b9d2f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column(
            "excluded_places",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("profiles", "excluded_places")
