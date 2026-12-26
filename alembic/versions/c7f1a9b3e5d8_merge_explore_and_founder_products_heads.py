"""merge explore and founder products heads

Revision ID: c7f1a9b3e5d8
Revises: a3c8e1f2b4d6, b5d8e2f4a1c7
Create Date: 2026-12-18 00:00:00.000000

"""
from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = 'c7f1a9b3e5d8'
down_revision: Union[str, Sequence[str], None] = ('a3c8e1f2b4d6', 'b5d8e2f4a1c7')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
