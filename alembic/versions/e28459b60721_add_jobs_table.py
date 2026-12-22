"""add jobs table

Jobs is a shared pool, not scoped by user_id like every other table in this
schema: it holds public job-posting data surfaced by any user's research,
deduped across everyone on (domain, title) rather than owned by whoever
researched it first. See inroad-docs docs/architecture/async-jobs.md for the reasoning.

Revision ID: e28459b60721
Revises: d4a8e2f6b913
Create Date: 2026-08-19 17:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'e28459b60721'
down_revision: Union[str, Sequence[str], None] = 'd4a8e2f6b913'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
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
        sa.Column('title', sa.Text(), nullable=False),
        sa.Column('url', sa.Text(), nullable=True),
        sa.Column('source', sa.Text(), nullable=True),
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
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('domain', 'title', name='jobs_domain_title_key'),
        sa.CheckConstraint(
            "source is null or source in ('greenhouse', 'lever', 'ashby', 'careers-page')",
            name='jobs_source_check',
        ),
    )
    op.create_index('jobs_last_seen_at_idx', 'jobs', ['last_seen_at'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('jobs_last_seen_at_idx', table_name='jobs')
    op.drop_table('jobs')
