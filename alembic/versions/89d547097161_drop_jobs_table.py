"""drop jobs table

The shared job board is being removed: roles a research run finds live only
on companies.sample_roles now, same as before the board existed. jobs was
built and populated for the board's read side, which no longer has a reader.

Revision ID: 89d547097161
Revises: f1b7c30d9a24
Create Date: 2026-08-20 18:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '89d547097161'
down_revision: Union[str, Sequence[str], None] = 'f1b7c30d9a24'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_index('jobs_open_posted_at_idx', table_name='jobs')
    op.drop_index('jobs_last_seen_at_idx', table_name='jobs')
    op.drop_table('jobs')


def downgrade() -> None:
    """Downgrade schema."""
    op.create_table(
        'jobs',
        sa.Column(
            'id',
            postgresql.UUID(as_uuid=True),
            server_default=sa.text('gen_random_uuid()'),
            nullable=False,
        ),
        sa.Column('domain', sa.Text(), nullable=False),
        sa.Column('company_name', sa.Text(), nullable=False),
        sa.Column('external_id', sa.Text(), nullable=False),
        sa.Column('title', sa.Text(), nullable=False),
        sa.Column('url', sa.Text(), nullable=True),
        sa.Column('source', sa.Text(), nullable=True),
        sa.Column('location', sa.Text(), nullable=True),
        sa.Column('remote', sa.Boolean(), nullable=True),
        sa.Column('department', sa.Text(), nullable=True),
        sa.Column('employment_type', sa.Text(), nullable=True),
        sa.Column('posted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            'apply_url_state',
            sa.Text(),
            server_default=sa.text("'unverified'"),
            nullable=False,
        ),
        sa.Column(
            'discovered_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column(
            'last_seen_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('domain', 'external_id', name='jobs_domain_external_id_key'),
        sa.CheckConstraint(
            "apply_url_state in ('verified', 'board', 'fallback', 'unverified')",
            name='jobs_apply_url_state_check',
        ),
    )
    op.create_index('jobs_last_seen_at_idx', 'jobs', ['last_seen_at'])
    op.create_index(
        'jobs_open_posted_at_idx',
        'jobs',
        ['posted_at'],
        postgresql_where=sa.text('closed_at is null'),
    )
