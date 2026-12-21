"""add sending mode and the automatic send log

user_settings.sending_mode (manual by default) says who decides that a
drafted first message goes out. outreach_send_log records what automatic
sending did and why. Additive: existing rows read as manual.

Revision ID: a7d3c5e19b24
Revises: c4a9e7b2d130
Create Date: 2026-12-21 22:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a7d3c5e19b24'
down_revision: Union[str, Sequence[str], None] = 'c4a9e7b2d130'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'user_settings',
        sa.Column('sending_mode', sa.Text(), server_default='manual', nullable=False),
    )
    op.create_check_constraint(
        'user_settings_sending_mode_check',
        'user_settings',
        "sending_mode in ('manual', 'automatic')",
    )
    op.create_table(
        'outreach_send_log',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('goal_id', sa.UUID(), nullable=False),
        sa.Column('person_id', sa.UUID(), nullable=False),
        sa.Column('sequence_index', sa.Integer(), nullable=False),
        sa.Column('action', sa.Text(), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('send_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['goal_id'], ['goals.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['person_id'], ['people.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.CheckConstraint("action in ('scheduled', 'skipped')", name='outreach_send_log_action_check'),
    )
    op.create_index(
        'outreach_send_log_user_created_idx', 'outreach_send_log', ['user_id', 'created_at']
    )


def downgrade() -> None:
    op.drop_index('outreach_send_log_user_created_idx', table_name='outreach_send_log')
    op.drop_table('outreach_send_log')
    op.drop_constraint('user_settings_sending_mode_check', 'user_settings', type_='check')
    op.drop_column('user_settings', 'sending_mode')
