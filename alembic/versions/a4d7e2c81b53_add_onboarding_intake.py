"""add onboarding intake

The intake conversation's card and how many model calls it has used, kept on the
onboarding draft so a refresh resumes it and the draft's deletion removes it.

Revision ID: a4d7e2c81b53
Revises: 3d94521afb37
Create Date: 2026-12-23 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'a4d7e2c81b53'
down_revision: Union[str, Sequence[str], None] = '3d94521afb37'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'onboarding_drafts',
        sa.Column('intake', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        'onboarding_drafts',
        sa.Column('intake_turns', sa.Integer(), server_default=sa.text('0'), nullable=False),
    )


def downgrade() -> None:
    op.drop_column('onboarding_drafts', 'intake_turns')
    op.drop_column('onboarding_drafts', 'intake')
