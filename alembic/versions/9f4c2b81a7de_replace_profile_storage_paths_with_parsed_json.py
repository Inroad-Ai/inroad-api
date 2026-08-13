"""replace profile storage paths with parsed json

Revision ID: 9f4c2b81a7de
Revises: 7d2a1e6f3b04
Create Date: 2026-08-13 11:42:55.104882

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '9f4c2b81a7de'
down_revision: Union[str, Sequence[str], None] = '7d2a1e6f3b04'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'profiles', sa.Column('career_arc_parsed_json', postgresql.JSONB(), nullable=True)
    )
    # The paths pointed into Supabase Storage buckets that no longer exist,
    # and files are not persisted at all now: only the parsed result is.
    op.drop_column('profiles', 'resume_storage_path')
    op.drop_column('profiles', 'career_arc_storage_path')


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column('profiles', sa.Column('career_arc_storage_path', sa.Text(), nullable=True))
    op.add_column('profiles', sa.Column('resume_storage_path', sa.Text(), nullable=True))
    op.drop_column('profiles', 'career_arc_parsed_json')
