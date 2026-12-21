"""add profile career field, specialties and shifts

Revision ID: b71e0c4d9a2f
Revises: f98473ff51f0
Create Date: 2026-12-19 21:40:00.000000

career_field holds the field a person picked (app/services/career_fields.py
keys); when empty the field is detected from their job titles.
Licences are not a column: they are certificates in resume_parsed_json.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b71e0c4d9a2f"
down_revision: Union[str, Sequence[str], None] = "f98473ff51f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("profiles", sa.Column("career_field", sa.Text(), nullable=True))
    op.add_column(
        "profiles",
        sa.Column(
            "specialties",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    op.add_column(
        "profiles",
        sa.Column(
            "shifts",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("profiles", "shifts")
    op.drop_column("profiles", "specialties")
    op.drop_column("profiles", "career_field")
