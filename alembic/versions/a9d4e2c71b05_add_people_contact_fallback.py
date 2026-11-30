"""add people.contact_fallback

Marks a pick that is only a way in, not someone who decides on the hire (a
founder at a large company): it is shown with that caveat and never becomes
the primary contact or spends the user's enrichment credits on its own.

Revision ID: a9d4e2c71b05
Revises: 4173e4341c1f
Create Date: 2026-11-29 21:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a9d4e2c71b05'
down_revision: Union[str, Sequence[str], None] = '4173e4341c1f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'people',
        sa.Column('contact_fallback', sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('people', 'contact_fallback')
