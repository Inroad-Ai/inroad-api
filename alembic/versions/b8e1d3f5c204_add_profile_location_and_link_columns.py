"""add profile location and link columns

Revision ID: b8e1d3f5c204
Revises: 9f4c2b81a7de
Create Date: 2026-08-14 10:18:03.221947

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b8e1d3f5c204'
down_revision: Union[str, Sequence[str], None] = '9f4c2b81a7de'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Skills, work history and education deliberately do not get columns:
    # they go into the existing resume_parsed_json. Nothing queries them
    # individually yet, and normalizing now would solve a filtering problem
    # that does not exist.
    op.add_column('profiles', sa.Column('location', sa.Text(), nullable=True))
    op.add_column('profiles', sa.Column('linkedin_url', sa.Text(), nullable=True))
    op.add_column('profiles', sa.Column('github_url', sa.Text(), nullable=True))
    op.add_column('profiles', sa.Column('portfolio_url', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('profiles', 'portfolio_url')
    op.drop_column('profiles', 'github_url')
    op.drop_column('profiles', 'linkedin_url')
    op.drop_column('profiles', 'location')
