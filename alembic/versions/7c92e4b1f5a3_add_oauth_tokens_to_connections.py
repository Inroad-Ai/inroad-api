"""add oauth tokens to connections

Apollo moved from a pasted API key to OAuth (authorization code + refresh),
so connections needs somewhere to hold an access token, a refresh token,
and when the access token expires - encrypted_api_key alone can't represent
that. encrypted_api_key becomes nullable rather than being replaced: it's
still exactly right for whichever future provider (Lusha, ContactOut) turns
out to be API-key-only rather than OAuth. A given row only ever populates
one side or the other; which one is decided per provider in
services/connections.py, not by a CHECK constraint here.

Revision ID: 7c92e4b1f5a3
Revises: 1a6f9d34c8b2
Create Date: 2026-08-26 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7c92e4b1f5a3'
down_revision: Union[str, Sequence[str], None] = '1a6f9d34c8b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.alter_column('connections', 'encrypted_api_key', existing_type=sa.Text(), nullable=True)
    op.add_column('connections', sa.Column('encrypted_access_token', sa.Text(), nullable=True))
    op.add_column('connections', sa.Column('encrypted_refresh_token', sa.Text(), nullable=True))
    op.add_column(
        'connections', sa.Column('token_expires_at', sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    """Downgrade schema."""
    # An OAuth-only row (encrypted_api_key NULL, e.g. any Apollo connection)
    # can't be represented once encrypted_api_key goes back to NOT NULL -
    # there's no key to backfill it with. Downgrading away OAuth support
    # means giving up those connections, not leaving the column impossible
    # to restore.
    op.execute("DELETE FROM connections WHERE encrypted_api_key IS NULL")
    op.drop_column('connections', 'token_expires_at')
    op.drop_column('connections', 'encrypted_refresh_token')
    op.drop_column('connections', 'encrypted_access_token')
    op.alter_column('connections', 'encrypted_api_key', existing_type=sa.Text(), nullable=False)
