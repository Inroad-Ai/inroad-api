"""add the nightly routine settings

Off by default. routine_hour is the person's local hour (0 to 23) in
`timezone`; routine_daily_limit caps what one night drafts; routine_last_run_at
keeps a night from running twice.

Revision ID: b8e4d6f20c35
Revises: a7d3c5e19b24
Create Date: 2026-12-21 23:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b8e4d6f20c35'
down_revision: Union[str, Sequence[str], None] = 'a7d3c5e19b24'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('user_settings', sa.Column('routine_enabled', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.add_column('user_settings', sa.Column('routine_hour', sa.SmallInteger(), server_default='21', nullable=False))
    op.add_column('user_settings', sa.Column('timezone', sa.Text(), server_default='UTC', nullable=False))
    op.add_column('user_settings', sa.Column('routine_daily_limit', sa.SmallInteger(), server_default='10', nullable=False))
    op.add_column('user_settings', sa.Column('routine_last_run_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint('user_settings_routine_hour_check', 'user_settings', 'routine_hour between 0 and 23')
    op.create_check_constraint('user_settings_routine_limit_check', 'user_settings', 'routine_daily_limit between 1 and 30')


def downgrade() -> None:
    op.drop_constraint('user_settings_routine_limit_check', 'user_settings', type_='check')
    op.drop_constraint('user_settings_routine_hour_check', 'user_settings', type_='check')
    for column in ('routine_last_run_at', 'routine_daily_limit', 'timezone', 'routine_hour', 'routine_enabled'):
        op.drop_column('user_settings', column)
