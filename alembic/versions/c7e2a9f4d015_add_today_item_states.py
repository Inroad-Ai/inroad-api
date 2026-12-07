"""add today_item_states

What the user did with an item on Today (snoozed it, marked it done). The
items are derived on every read, so only the user's own actions are stored.

Revision ID: c7e2a9f4d015
Revises: b3f6a81d4c27
Create Date: 2026-12-05 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c7e2a9f4d015'
down_revision: Union[str, Sequence[str], None] = 'b3f6a81d4c27'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'today_item_states',
        sa.Column(
            'id', postgresql.UUID(as_uuid=True), server_default=sa.text('gen_random_uuid()'),
            nullable=False,
        ),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('company_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('snoozed_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('done_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            "kind in ('reply', 'interview', 'follow_up', 'reach_out')",
            name='today_item_states_kind_check',
        ),
        sa.CheckConstraint(
            'snoozed_until is not null or done_at is not null',
            name='today_item_states_has_state_check',
        ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'user_id', 'company_id', 'kind', name='today_item_states_user_company_kind_key'
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('today_item_states')
