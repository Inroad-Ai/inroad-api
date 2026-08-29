"""add outreach_drafts.sequence_index

Widens outreach_drafts from one row per (person, channel) to one row per
(person, channel, sequence position): 0 is the initial message, 1..N are
follow-ups. Existing rows default to 0, i.e. they become the initial
message in their sequence.

Revision ID: 04b6e91fa238
Revises: f3a8c92d1b67
Create Date: 2026-08-27 09:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '04b6e91fa238'
down_revision: Union[str, Sequence[str], None] = 'f3a8c92d1b67'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'outreach_drafts',
        sa.Column('sequence_index', sa.Integer(), server_default='0', nullable=False),
    )
    op.drop_constraint('outreach_drafts_person_channel_key', 'outreach_drafts', type_='unique')
    op.create_unique_constraint(
        'outreach_drafts_person_channel_sequence_key',
        'outreach_drafts',
        ['person_id', 'channel', 'sequence_index'],
    )
    op.create_check_constraint(
        'outreach_drafts_sequence_index_check', 'outreach_drafts', 'sequence_index >= 0'
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('outreach_drafts_sequence_index_check', 'outreach_drafts', type_='check')
    op.drop_constraint(
        'outreach_drafts_person_channel_sequence_key', 'outreach_drafts', type_='unique'
    )
    op.create_unique_constraint(
        'outreach_drafts_person_channel_key', 'outreach_drafts', ['person_id', 'channel']
    )
    op.drop_column('outreach_drafts', 'sequence_index')
