"""add auth_tokens table and user google/verification columns

Revision ID: 7d2a1e6f3b04
Revises: 5b7e0d94c1a2
Create Date: 2026-08-13 10:04:11.320118

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.models.auth_token import AUTH_TOKEN_PURPOSES

# revision identifiers, used by Alembic.
revision: str = '7d2a1e6f3b04'
down_revision: Union[str, Sequence[str], None] = '5b7e0d94c1a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# create_type=False, so create_table doesn't try to emit CREATE TYPE a
# second time after the explicit create() below.
auth_token_purpose = postgresql.ENUM(
    *AUTH_TOKEN_PURPOSES, name='auth_token_purpose', create_type=False
)


def upgrade() -> None:
    """Upgrade schema."""
    auth_token_purpose.create(op.get_bind(), checkfirst=True)

    op.create_table(
        'auth_tokens',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('purpose', auth_token_purpose, nullable=False),
        sa.Column('token_hash', sa.String(), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token_hash'),
    )
    op.create_index(op.f('ix_auth_tokens_user_id'), 'auth_tokens', ['user_id'], unique=False)

    op.add_column('users', sa.Column('google_sub', sa.String(), nullable=True))
    op.add_column('users', sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f('ix_users_google_sub'), 'users', ['google_sub'], unique=True)
    op.alter_column('users', 'hashed_password', existing_type=sa.String(), nullable=True)

    # Accounts that predate email verification were usable before this ran;
    # locking them out retroactively would be a regression, not a fix.
    op.execute('UPDATE users SET email_verified_at = now() WHERE email_verified_at IS NULL')


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("UPDATE users SET hashed_password = '' WHERE hashed_password IS NULL")
    op.alter_column('users', 'hashed_password', existing_type=sa.String(), nullable=False)
    op.drop_index(op.f('ix_users_google_sub'), table_name='users')
    op.drop_column('users', 'email_verified_at')
    op.drop_column('users', 'google_sub')

    op.drop_index(op.f('ix_auth_tokens_user_id'), table_name='auth_tokens')
    op.drop_table('auth_tokens')
    auth_token_purpose.drop(op.get_bind(), checkfirst=True)
