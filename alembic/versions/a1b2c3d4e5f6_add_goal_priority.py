"""add goal priority

Revision ID: a1b2c3d4e5f6
Revises: d4f1a7c2e590
Create Date: 2026-12-14 22:57:45.406393

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "d4f1a7c2e590"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "goals", sa.Column("priority", sa.Integer(), server_default=sa.text("0"), nullable=False)
    )
    op.add_column("pipeline_runs", sa.Column("handed_off_to", sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("pipeline_runs", "handed_off_to")
    op.drop_column("goals", "priority")
