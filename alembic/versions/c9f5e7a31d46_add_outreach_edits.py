"""add outreach edits

The drafted and edited email body, so the next draft can follow how the
person writes. Only the latest few per user are kept.

Revision ID: c9f5e7a31d46
Revises: b8e4d6f20c35
Create Date: 2026-12-21 23:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c9f5e7a31d46'
down_revision: Union[str, Sequence[str], None] = 'b8e4d6f20c35'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'outreach_edits',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('person_id', sa.UUID(), nullable=False),
        sa.Column('sequence_index', sa.Integer(), nullable=False),
        sa.Column('before', sa.Text(), nullable=False),
        sa.Column('after', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['person_id'], ['people.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('outreach_edits_user_created_idx', 'outreach_edits', ['user_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('outreach_edits_user_created_idx', table_name='outreach_edits')
    op.drop_table('outreach_edits')
