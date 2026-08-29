"""add user_settings table

One row per user, holding the outreach follow-up cadence preference
(light/standard/aggressive). Created lazily on first write, not backfilled
for existing users - reading before a row exists is the default cadence.

Revision ID: f3a8c92d1b67
Revises: d3f7b1a9c452
Create Date: 2026-08-27 09:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.models.user_settings import CADENCE_VALUES


# revision identifiers, used by Alembic.
revision: str = 'f3a8c92d1b67'
down_revision: Union[str, Sequence[str], None] = 'd3f7b1a9c452'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'user_settings',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('follow_up_cadence', sa.Text(), server_default='standard', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id'),
        sa.CheckConstraint(
            _in_list('follow_up_cadence', CADENCE_VALUES),
            name='user_settings_follow_up_cadence_check',
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('user_settings')
