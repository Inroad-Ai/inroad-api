"""people.contact_rank / contact_reason: who to contact at a company

Set by the contact picker after research: 1 is the first person to contact
about the role, with the reason shown to the user. Null for everyone else.

Revision ID: d4f2a7b9c813
Revises: c3e8a1f5b207
Create Date: 2026-10-31 22:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'd4f2a7b9c813'
down_revision: Union[str, Sequence[str], None] = 'c3e8a1f5b207'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('people', sa.Column('contact_rank', sa.SmallInteger(), nullable=True))
    op.add_column('people', sa.Column('contact_reason', sa.Text(), nullable=True))
    op.create_check_constraint(
        'people_contact_rank_check', 'people', 'contact_rank is null or contact_rank between 1 and 3'
    )


def downgrade() -> None:
    op.drop_constraint('people_contact_rank_check', 'people', type_='check')
    op.drop_column('people', 'contact_reason')
    op.drop_column('people', 'contact_rank')
