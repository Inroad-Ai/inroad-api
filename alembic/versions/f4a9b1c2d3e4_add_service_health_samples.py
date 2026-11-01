"""add Phase 3 service health samples

Revision ID: f4a9b1c2d3e4
Revises: e2b4c6d8f0a1
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f4a9b1c2d3e4"
down_revision: str | Sequence[str] | None = "e2b4c6d8f0a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "service_health_samples",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "checked_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("service", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
    )
    op.create_index(
        "ix_service_health_samples_checked_at", "service_health_samples", ["checked_at"]
    )
    op.create_index(
        "ix_service_health_samples_service_checked",
        "service_health_samples",
        ["service", "checked_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_service_health_samples_service_checked", table_name="service_health_samples")
    op.drop_index("ix_service_health_samples_checked_at", table_name="service_health_samples")
    op.drop_table("service_health_samples")
