"""join llm usage events and people outcomes

Revision ID: 57c304ffb1b5
Revises: b3f6a81d4c27, d7e9f0a1b2c3
Create Date: 2026-12-04 00:52:40.655926

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '57c304ffb1b5'
down_revision: Union[str, Sequence[str], None] = ('b3f6a81d4c27', 'd7e9f0a1b2c3')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
