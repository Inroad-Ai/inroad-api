"""widen jobs for role detail and apply-url verification

Adds the columns a verified, filterable job board needs, and moves the dedup
key off (domain, title).

(domain, title) collapses genuinely distinct roles: one Greenhouse board can
list the same title in six countries, and all six become one row. external_id
is the source's own posting id where it has one, so those stay distinct.
Sources that only ever saw a title (careers-page) get a hash of domain and
title, which is the key they already had.

The source CHECK constraints on jobs and companies are dropped. They pin the
set of platforms into the schema, so adding one meant a migration on top of
the module that reads it, and the module is now the only place that list
should live.

Revision ID: f1b7c30d9a24
Revises: e28459b60721
Create Date: 2026-08-20 16:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f1b7c30d9a24'
down_revision: Union[str, Sequence[str], None] = 'e28459b60721'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('jobs', sa.Column('external_id', sa.Text(), nullable=True))
    op.add_column('jobs', sa.Column('location', sa.Text(), nullable=True))
    op.add_column('jobs', sa.Column('remote', sa.Boolean(), nullable=True))
    op.add_column('jobs', sa.Column('department', sa.Text(), nullable=True))
    op.add_column('jobs', sa.Column('employment_type', sa.Text(), nullable=True))
    op.add_column('jobs', sa.Column('posted_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('jobs', sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        'jobs',
        sa.Column(
            'apply_url_state',
            sa.Text(),
            server_default=sa.text("'unverified'"),
            nullable=False,
        ),
    )

    # Existing rows were keyed on (domain, title), so the hash of exactly
    # those two reproduces the identity they already had - no row merges or
    # splits on the way through.
    op.execute(
        "update jobs set external_id = "
        "substr(encode(sha256((domain || '|' || title)::bytea), 'hex'), 1, 16)"
    )
    op.alter_column('jobs', 'external_id', nullable=False)

    op.drop_constraint('jobs_domain_title_key', 'jobs', type_='unique')
    op.create_unique_constraint(
        'jobs_domain_external_id_key', 'jobs', ['domain', 'external_id']
    )

    op.drop_constraint('jobs_source_check', 'jobs', type_='check')
    op.drop_constraint('companies_hiring_source_check', 'companies', type_='check')

    op.create_check_constraint(
        'jobs_apply_url_state_check',
        'jobs',
        "apply_url_state in ('verified', 'board', 'fallback', 'unverified')",
    )
    # The board's default read is open roles, newest first.
    op.create_index(
        'jobs_open_posted_at_idx',
        'jobs',
        ['posted_at'],
        postgresql_where=sa.text('closed_at is null'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('jobs_open_posted_at_idx', table_name='jobs')
    op.drop_constraint('jobs_apply_url_state_check', 'jobs', type_='check')

    op.create_check_constraint(
        'companies_hiring_source_check',
        'companies',
        "hiring_source is null or hiring_source in "
        "('greenhouse', 'lever', 'ashby', 'careers-page')",
    )
    op.create_check_constraint(
        'jobs_source_check',
        'jobs',
        "source is null or source in ('greenhouse', 'lever', 'ashby', 'careers-page')",
    )

    # (domain, title) is narrower than the key it replaces, so anything that
    # became distinct under external_id has to go before it can be restored.
    op.execute(
        "delete from jobs a using jobs b "
        "where a.domain = b.domain and a.title = b.title and a.ctid > b.ctid"
    )
    op.drop_constraint('jobs_domain_external_id_key', 'jobs', type_='unique')
    op.create_unique_constraint('jobs_domain_title_key', 'jobs', ['domain', 'title'])

    for column in (
        'apply_url_state', 'closed_at', 'posted_at', 'employment_type',
        'department', 'remote', 'location', 'external_id',
    ):
        op.drop_column('jobs', column)
