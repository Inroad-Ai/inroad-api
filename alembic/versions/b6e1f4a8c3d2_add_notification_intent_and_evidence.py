"""add notification intent and evidence

Revision ID: b6e1f4a8c3d2
Revises: a4d9e2c7f1b3
Create Date: 2026-11-14 13:00:00.000000

An opportunity alert is about a company: how strongly its public evidence
says it is hiring, and that evidence, as inroad-intelligence sent them.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b6e1f4a8c3d2"
down_revision: Union[str, Sequence[str], None] = "a4d9e2c7f1b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("notifications", sa.Column("intent", sa.Float(), nullable=True))
    op.add_column(
        "notifications",
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("notifications", "evidence")
    op.drop_column("notifications", "intent")
