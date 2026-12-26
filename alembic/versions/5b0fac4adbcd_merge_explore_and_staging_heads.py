"""merge explore and staging heads

Revision ID: 5b0fac4adbcd
Revises: 5b9e3d1c7a42, a4d7e2c81b53
Create Date: 2026-12-25 00:34:03.878253

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5b0fac4adbcd'
down_revision: Union[str, Sequence[str], None] = ('5b9e3d1c7a42', 'a4d7e2c81b53')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
