"""add daily review opt in to user settings

Revision ID: 64610980ff6a
Revises: aa65c0f95b82
Create Date: 2026-12-16 04:29:43.659767

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '64610980ff6a'
down_revision: Union[str, Sequence[str], None] = 'aa65c0f95b82'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # On unless the person turns it off; the job only reaches people who signed
    # in lately, and it never sends anything without their approval.
    op.add_column(
        "user_settings",
        sa.Column(
            "daily_review_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
    )


def downgrade() -> None:
    op.drop_column("user_settings", "daily_review_enabled")
