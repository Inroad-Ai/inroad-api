"""add auto follow ups

A switch, off by default, that lets automatic sending also schedule follow-ups
the governor says are due. It does nothing in manual mode.

Revision ID: 3d94521afb37
Revises: c9f5e7a31d46
Create Date: 2026-12-22 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '3d94521afb37'
down_revision: Union[str, Sequence[str], None] = 'c9f5e7a31d46'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'user_settings',
        sa.Column('auto_follow_ups', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    )


def downgrade() -> None:
    op.drop_column('user_settings', 'auto_follow_ups')
