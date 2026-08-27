"""add companies logo_url column and ashby hiring source

Revision ID: d4a8e2f6b913
Revises: c1a9f4e7d316
Create Date: 2026-08-19 16:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd4a8e2f6b913'
down_revision: Union[str, Sequence[str], None] = 'c1a9f4e7d316'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('companies', sa.Column('logo_url', sa.Text(), nullable=True))
    op.drop_constraint('companies_hiring_source_check', 'companies', type_='check')
    op.create_check_constraint(
        'companies_hiring_source_check',
        'companies',
        "hiring_source is null or hiring_source in ('greenhouse', 'lever', 'ashby', 'careers-page')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('companies_hiring_source_check', 'companies', type_='check')
    op.create_check_constraint(
        'companies_hiring_source_check',
        'companies',
        "hiring_source is null or hiring_source in ('greenhouse', 'lever', 'careers-page')",
    )
    op.drop_column('companies', 'logo_url')
