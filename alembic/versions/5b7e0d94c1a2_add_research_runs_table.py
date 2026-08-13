"""add research_runs table

Same shape as the Supabase-era public.research_runs table, with the foreign
keys pointing at this database's own companies and users tables instead of
public.companies and auth.users, and no RLS policies: the db/ layer's
explicit user_id filter is the authorization boundary here.

Revision ID: 5b7e0d94c1a2
Revises: ab3c629a4828
Create Date: 2026-08-13 16:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '5b7e0d94c1a2'
down_revision: Union[str, Sequence[str], None] = 'ab3c629a4828'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'research_runs',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('company_id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('raw_response', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('partial', sa.Boolean(), nullable=False),
        sa.Column('from_cache', sa.Boolean(), nullable=False),
        sa.Column('elapsed_ms', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'research_runs_company_created_at_idx',
        'research_runs',
        ['company_id', sa.text('created_at DESC')],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('research_runs_company_created_at_idx', table_name='research_runs')
    op.drop_table('research_runs')
