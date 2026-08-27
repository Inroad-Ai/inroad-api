"""add outreach_drafts table

One row per (person, channel): the contact profile page drafts an email and
a LinkedIn DM together, and re-drafting overwrites rather than appending,
so there is no run history to model here yet.

Revision ID: a7f42c8d10be
Revises: 7c92e4b1f5a3
Create Date: 2026-08-26 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.models.outreach_draft import CHANNEL_VALUES


# revision identifiers, used by Alembic.
revision: str = 'a7f42c8d10be'
down_revision: Union[str, Sequence[str], None] = '7c92e4b1f5a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'outreach_drafts',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('person_id', sa.UUID(), nullable=False),
        sa.Column('channel', sa.Text(), nullable=False),
        sa.Column('subject', sa.Text(), nullable=True),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['person_id'], ['people.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('person_id', 'channel', name='outreach_drafts_person_channel_key'),
        sa.CheckConstraint(_in_list('channel', CHANNEL_VALUES), name='outreach_drafts_channel_check'),
    )
    op.create_index('outreach_drafts_user_person_idx', 'outreach_drafts', ['user_id', 'person_id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('outreach_drafts_user_person_idx', table_name='outreach_drafts')
    op.drop_table('outreach_drafts')
