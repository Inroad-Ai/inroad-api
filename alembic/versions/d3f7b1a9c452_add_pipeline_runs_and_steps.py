"""add pipeline_runs, pipeline_steps, and companies matched_role columns

Revision ID: d3f7b1a9c452
Revises: e5b3c71d92af
Create Date: 2026-08-18 09:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'd3f7b1a9c452'
down_revision: Union[str, Sequence[str], None] = 'e5b3c71d92af'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'pipeline_runs',
        sa.Column('id', postgresql.UUID(as_uuid=True), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.CheckConstraint("kind in ('company_match')", name='pipeline_runs_kind_check'),
        sa.CheckConstraint(
            "status in ('pending', 'running', 'completed', 'failed')",
            name='pipeline_runs_status_check',
        ),
    )
    op.create_index(
        'pipeline_runs_user_kind_status_idx', 'pipeline_runs', ['user_id', 'kind', 'status']
    )

    op.create_table(
        'pipeline_steps',
        sa.Column('id', postgresql.UUID(as_uuid=True), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('pipeline_run_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('step_name', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('input', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('output', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['pipeline_run_id'], ['pipeline_runs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.CheckConstraint(
            "status in ('started', 'succeeded', 'failed')", name='pipeline_steps_status_check'
        ),
    )
    op.create_index(
        'pipeline_steps_run_started_at_idx', 'pipeline_steps', ['pipeline_run_id', 'started_at']
    )

    # Set only when a company comes from a company-match run, not manual
    # domain research - null on everything researched by URL.
    op.add_column('companies', sa.Column('matched_role_title', sa.Text(), nullable=True))
    op.add_column('companies', sa.Column('matched_role_url', sa.Text(), nullable=True))
    op.add_column('companies', sa.Column('matched_posted_text', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('companies', 'matched_posted_text')
    op.drop_column('companies', 'matched_role_url')
    op.drop_column('companies', 'matched_role_title')
    op.drop_index('pipeline_steps_run_started_at_idx', table_name='pipeline_steps')
    op.drop_table('pipeline_steps')
    op.drop_index('pipeline_runs_user_kind_status_idx', table_name='pipeline_runs')
    op.drop_table('pipeline_runs')
