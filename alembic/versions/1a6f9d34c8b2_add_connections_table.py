"""add connections table

Per-user, per-provider API keys for third-party enrichment connectors
(Apollo first; Lusha and ContactOut are planned to follow as another
provider value, not a schema change). `provider` deliberately has no CHECK
constraint, unlike the `status` column and unlike other enum-like columns
elsewhere in this schema (e.g. people.stage) - the provider list is expected
to grow, and shipping a new one should never require a migration. It's
validated at the Pydantic/router layer instead.

Revision ID: 1a6f9d34c8b2
Revises: b2e38ce24111
Create Date: 2026-08-25 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.models.connection import CONNECTION_STATUS_VALUES


# revision identifiers, used by Alembic.
revision: str = '1a6f9d34c8b2'
down_revision: Union[str, Sequence[str], None] = 'b2e38ce24111'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'connections',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('provider', sa.Text(), nullable=False),
        sa.Column('encrypted_api_key', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), server_default=sa.text("'connected'"), nullable=False),
        sa.Column('last_validated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'provider', name='connections_user_provider_key'),
        sa.CheckConstraint(_in_list('status', CONNECTION_STATUS_VALUES), name='connections_status_check'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('connections')
