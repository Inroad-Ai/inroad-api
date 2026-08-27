"""add companies table

Same shape as the Supabase-era public.companies table, but the foreign key
points at this database's own users table instead of auth.users, and there
are no RLS policies: the db/ layer's explicit user_id filter is the
authorization boundary here.

The Supabase version stamped updated_at with a BEFORE UPDATE trigger. Here
that lives in the model (onupdate=now()), matching how profiles already
does it, so there's no trigger to create.

research_runs is deliberately not included: it migrates in its own pass,
along with the research service that writes it.

Revision ID: ab3c629a4828
Revises: 3c1f8a2b47d5
Create Date: 2026-08-13 14:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from app.models.company import STAGE_VALUES

# Inlined rather than imported: a migration is a snapshot of the schema at
# one revision, so it has to keep describing that revision after the model
# moves on. The hiring_source check this builds is dropped in f1b7c30d9a24.
HIRING_SOURCE_VALUES = ("greenhouse", "lever", "careers-page")


# revision identifiers, used by Alembic.
revision: str = 'ab3c629a4828'
down_revision: Union[str, Sequence[str], None] = '3c1f8a2b47d5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'companies',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('domain', sa.Text(), nullable=False),
        sa.Column('homepage_url', sa.Text(), nullable=True),
        sa.Column('homepage_title', sa.Text(), nullable=True),
        sa.Column('homepage_description', sa.Text(), nullable=True),
        sa.Column('is_hiring', sa.Boolean(), nullable=True),
        sa.Column('open_roles', sa.Integer(), nullable=True),
        sa.Column('hiring_source', sa.Text(), nullable=True),
        sa.Column('careers_url', sa.Text(), nullable=True),
        sa.Column(
            'sample_roles',
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column('stage', sa.Text(), server_default=sa.text("'researched'"), nullable=False),
        sa.Column('contacted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'domain', name='companies_user_domain_key'),
        sa.CheckConstraint(_in_list('stage', STAGE_VALUES), name='companies_stage_check'),
        sa.CheckConstraint(
            f"hiring_source is null or {_in_list('hiring_source', HIRING_SOURCE_VALUES)}",
            name='companies_hiring_source_check',
        ),
    )
    op.create_index('companies_user_stage_idx', 'companies', ['user_id', 'stage'])
    op.create_index('companies_user_contacted_at_idx', 'companies', ['user_id', 'contacted_at'])
    op.create_index('companies_user_created_at_idx', 'companies', ['user_id', 'created_at'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('companies_user_created_at_idx', table_name='companies')
    op.drop_index('companies_user_contacted_at_idx', table_name='companies')
    op.drop_index('companies_user_stage_idx', table_name='companies')
    op.drop_table('companies')
