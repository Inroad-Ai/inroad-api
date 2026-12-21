"""add scheduled_for to outreach drafts

Revision ID: aa65c0f95b82
Revises: d8e9efdfb018
Create Date: 2026-12-16 01:01:00.593229

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'aa65c0f95b82'
down_revision: Union[str, Sequence[str], None] = 'd8e9efdfb018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # When the user asked for this draft to go out; cleared by a send, an
    # edit, a redraft or a cancel.
    op.add_column(
        "outreach_drafts",
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("outreach_drafts", "scheduled_for")
