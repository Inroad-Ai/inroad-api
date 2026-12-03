"""add people trust and outcome columns, person_outcomes, enrichment_usage

Email trust (status, confidence, provider, checked time) and provenance on
people, the user's outcome per person with an append-only log of them, and
the per-user monthly count of provider lookups.

Revision ID: b3f6a81d4c27
Revises: a9d4e2c71b05
Create Date: 2026-11-30 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'b3f6a81d4c27'
down_revision: Union[str, Sequence[str], None] = 'a9d4e2c71b05'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OUTCOMES = "'bounced', 'wrong_person', 'no_reply'"


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('people', sa.Column('email_status', sa.Text(), nullable=True))
    op.add_column('people', sa.Column('email_confidence', sa.SmallInteger(), nullable=True))
    op.add_column('people', sa.Column('email_provider', sa.Text(), nullable=True))
    op.add_column('people', sa.Column('email_checked_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('people', sa.Column('first_found_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('people', sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('people', sa.Column('source_url', sa.Text(), nullable=True))
    op.add_column('people', sa.Column('outcome', sa.Text(), nullable=True))
    op.add_column('people', sa.Column('outcome_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        'people_outcome_check', 'people', f"outcome is null or outcome in ({_OUTCOMES})"
    )

    # An address read off the company's own page or posting is published. Rows
    # whose source carries a provider suffix came from a lookup and stay null.
    op.execute(
        "UPDATE people SET email_status = 'published' "
        "WHERE email IS NOT NULL AND source IN ('company-site', 'job-posting', 'team-page')"
    )
    op.execute("UPDATE people SET first_found_at = created_at, last_seen_at = updated_at")

    op.create_table(
        'person_outcomes',
        sa.Column('id', postgresql.UUID(as_uuid=True), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('person_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('outcome', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('source', sa.Text(), nullable=True),
        sa.Column('email_status', sa.Text(), nullable=True),
        sa.Column('email_provider', sa.Text(), nullable=True),
        sa.Column('contact_rank', sa.SmallInteger(), nullable=True),
        sa.Column('contact_fallback', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('was_primary', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.CheckConstraint(f"outcome in ({_OUTCOMES})", name='person_outcomes_outcome_check'),
        sa.ForeignKeyConstraint(['person_id'], ['people.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('person_outcomes_person_idx', 'person_outcomes', ['person_id', 'created_at'])
    op.create_index('person_outcomes_user_idx', 'person_outcomes', ['user_id'])

    op.create_table(
        'enrichment_usage',
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('month', sa.Date(), nullable=False),
        sa.Column('lookups', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id', 'month'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('enrichment_usage')
    op.drop_index('person_outcomes_user_idx', table_name='person_outcomes')
    op.drop_index('person_outcomes_person_idx', table_name='person_outcomes')
    op.drop_table('person_outcomes')
    op.drop_constraint('people_outcome_check', 'people', type_='check')
    for column in (
        'outcome_at', 'outcome', 'source_url', 'last_seen_at', 'first_found_at',
        'email_checked_at', 'email_provider', 'email_confidence', 'email_status',
    ):
        op.drop_column('people', column)
