"""add llm_assignments table

One row per (user, purpose) naming which provider and model that user's
request-scoped LLM calls should use, overriding the platform default for
that user only. Created lazily on first assignment, not backfilled - absent
means the platform default.

Revision ID: b4f1a2c7d9e0
Revises: 8c2f6d4b1e57
Create Date: 2026-09-02 09:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# Inlined, not imported from the model: a migration must keep meaning what
# it meant when it ran, whatever the model's list later becomes.
PURPOSE_VALUES = ("outreach_draft",)


# revision identifiers, used by Alembic.
revision: str = 'b4f1a2c7d9e0'
down_revision: Union[str, Sequence[str], None] = '8c2f6d4b1e57'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'llm_assignments',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('purpose', sa.Text(), nullable=False),
        sa.Column('provider', sa.Text(), nullable=False),
        sa.Column('model', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id', 'purpose', name='llm_assignments_user_purpose_key'),
        sa.CheckConstraint(
            _in_list('purpose', PURPOSE_VALUES),
            name='llm_assignments_purpose_check',
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('llm_assignments')
