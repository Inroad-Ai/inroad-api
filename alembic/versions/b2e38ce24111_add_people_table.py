"""add people table

People found at a company - founders, execs, HR, recruiters, employees -
get their own table rather than a JSON column on companies: unlike
sample_roles, a person has an independent lifecycle (a pipeline stage that
changes over time via its own action, not just on re-research).

companies.primary_contact_id is added here too, in the same revision,
since it's a foreign key onto this table and can't exist before it does.

Revision ID: b2e38ce24111
Revises: 89d547097161
Create Date: 2026-08-24 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.models.person import ROLE_VALUES, STAGE_VALUES


# revision identifiers, used by Alembic.
revision: str = 'b2e38ce24111'
down_revision: Union[str, Sequence[str], None] = '89d547097161'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'people',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('company_id', sa.UUID(), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('role_category', sa.Text(), nullable=False),
        sa.Column('title', sa.Text(), nullable=True),
        sa.Column('email', sa.Text(), nullable=True),
        sa.Column('linkedin_url', sa.Text(), nullable=True),
        sa.Column('source', sa.Text(), nullable=True),
        sa.Column('dedup_key', sa.Text(), nullable=False),
        sa.Column('stage', sa.Text(), server_default=sa.text("'found'"), nullable=False),
        sa.Column('contacted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'dedup_key', name='people_company_dedup_key_key'),
        sa.CheckConstraint(_in_list('role_category', ROLE_VALUES), name='people_role_category_check'),
        sa.CheckConstraint(_in_list('stage', STAGE_VALUES), name='people_stage_check'),
    )
    op.create_index('people_user_company_idx', 'people', ['user_id', 'company_id'])

    op.add_column('companies', sa.Column('primary_contact_id', sa.UUID(), nullable=True))
    op.create_foreign_key(
        'companies_primary_contact_id_fkey',
        'companies',
        'people',
        ['primary_contact_id'],
        ['id'],
        ondelete='SET NULL',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('companies_primary_contact_id_fkey', 'companies', type_='foreignkey')
    op.drop_column('companies', 'primary_contact_id')

    op.drop_index('people_user_company_idx', table_name='people')
    op.drop_table('people')
