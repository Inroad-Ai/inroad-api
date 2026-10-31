"""profiles.regions: where a person open to relocation would move

Click-only region codes from onboarding, never free text; inroad-api maps
each code to countries when it checks a posting. Empty means no region was
chosen.

Revision ID: c3e8a1f5b207
Revises: a7d2e9f3c641
Create Date: 2026-10-31 19:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'c3e8a1f5b207'
down_revision: Union[str, Sequence[str], None] = 'a7d2e9f3c641'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REGIONS = (
    'pakistan', 'middle_east', 'gulf_saudi', 'uae', 'europe', 'uk', 'us', 'canada', 'worldwide',
)


def upgrade() -> None:
    op.add_column(
        'profiles',
        sa.Column(
            'regions',
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    allowed = ", ".join(f"'{region}'" for region in REGIONS)
    op.create_check_constraint(
        'profiles_regions_check', 'profiles', f"regions <@ ARRAY[{allowed}]::text[]"
    )


def downgrade() -> None:
    op.drop_constraint('profiles_regions_check', 'profiles', type_='check')
    op.drop_column('profiles', 'regions')
