"""merge career arc and upstream heads

Revision ID: 4173e4341c1f
Revises: b6e1f4a8c3d2, c5a8d1e9f302
Create Date: 2026-11-16 17:08:06.187135

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '4173e4341c1f'
down_revision: Union[str, Sequence[str], None] = ('b6e1f4a8c3d2', 'c5a8d1e9f302')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
