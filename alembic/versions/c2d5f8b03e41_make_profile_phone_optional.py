"""profile phone is optional: onboarding no longer asks for it.

Revision ID: c2d5f8b03e41
Revises: b1c4e7a92d30
"""

from typing import Sequence, Union

from alembic import op

revision: str = "c2d5f8b03e41"
down_revision: Union[str, Sequence[str], None] = "b1c4e7a92d30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("profiles", "phone", nullable=True)


def downgrade() -> None:
    op.execute("UPDATE profiles SET phone = '' WHERE phone IS NULL")
    op.alter_column("profiles", "phone", nullable=False)
