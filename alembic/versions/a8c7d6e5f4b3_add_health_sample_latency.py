"""add health sample latency and status constraint

Revision ID: a8c7d6e5f4b3
Revises: f4a9b1c2d3e4
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a8c7d6e5f4b3"
down_revision: str | Sequence[str] | None = "f4a9b1c2d3e4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("service_health_samples", sa.Column("latency_ms", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "ck_service_health_status",
        "service_health_samples",
        "status IN ('ok', 'degraded', 'down')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_service_health_status", "service_health_samples", type_="check")
    op.drop_column("service_health_samples", "latency_ms")
