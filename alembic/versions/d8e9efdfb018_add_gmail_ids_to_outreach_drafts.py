"""add gmail ids to outreach drafts

Revision ID: d8e9efdfb018
Revises: 05465387b25e
Create Date: 2026-12-16 00:53:04.468870

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd8e9efdfb018'
down_revision: Union[str, Sequence[str], None] = '05465387b25e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Where a sent email lives in the sender's Gmail: follow-ups go into the
    # same thread, and a reply there ends the sequence.
    op.add_column("outreach_drafts", sa.Column("gmail_thread_id", sa.Text(), nullable=True))
    op.add_column("outreach_drafts", sa.Column("gmail_message_id", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("outreach_drafts", "gmail_message_id")
    op.drop_column("outreach_drafts", "gmail_thread_id")
