"""add profile x url

Revision ID: 6a9c3d7e2f10
Revises: 04b6e91fa238
Create Date: 2026-08-31 13:10:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "6a9c3d7e2f10"
down_revision: Union[str, Sequence[str], None] = "04b6e91fa238"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("profiles", sa.Column("x_url", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("profiles", "x_url")
