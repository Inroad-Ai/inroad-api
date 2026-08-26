"""add outreach_drafts.sent_at

Guards against sending the same outreach email twice. Nothing recorded that
a send had happened, so a reloaded page re-enabled the Send button and the
backend had no way to tell a second click from the first.

Revision ID: e5b3c71d92af
Revises: a7f42c8d10be
Create Date: 2026-08-26 12:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e5b3c71d92af'
down_revision: Union[str, Sequence[str], None] = 'a7f42c8d10be'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('outreach_drafts', sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('outreach_drafts', 'sent_at')
