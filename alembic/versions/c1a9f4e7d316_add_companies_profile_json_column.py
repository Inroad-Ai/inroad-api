"""add companies profile_json column

Revision ID: c1a9f4e7d316
Revises: b8e1d3f5c204
Create Date: 2026-08-17 09:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'c1a9f4e7d316'
down_revision: Union[str, Sequence[str], None] = 'b8e1d3f5c204'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Synthesized CompanyProfile fields (what they do, problem solved, intro,
    # tech stack, size, funding). JSONB, not separate columns: nothing here
    # needs per-field querying yet, same reasoning as profiles.resume_parsed_json.
    op.add_column('companies', sa.Column('profile_json', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('companies', 'profile_json')
