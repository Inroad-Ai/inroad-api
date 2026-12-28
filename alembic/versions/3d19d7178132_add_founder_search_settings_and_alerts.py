"""add founder search settings and alerts

How often a founder product is searched again, whether the founder is waiting
to hear of new companies, and the notices that tell them.

Revision ID: 3d19d7178132
Revises: 6f1d3a9c2b84
Create Date: 2026-12-28 13:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "3d19d7178132"
down_revision: Union[str, Sequence[str], None] = "6f1d3a9c2b84"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _uuid(name: str, **kwargs) -> sa.Column:
    return sa.Column(name, postgresql.UUID(as_uuid=True), nullable=False, **kwargs)


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "founder_search_settings",
        _uuid("product_id"),
        _uuid("user_id"),
        _uuid("goal_id"),
        sa.Column("frequency", sa.Text(), server_default=sa.text("'off'"), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("watching", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _now("updated_at"),
        sa.ForeignKeyConstraint(["product_id"], ["founder_products.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["goal_id"], ["goals.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("product_id"),
        sa.CheckConstraint(
            "frequency in ('off', 'daily', 'weekly')",
            name="founder_search_settings_frequency_check",
        ),
    )
    op.create_index(
        "founder_search_settings_due_idx",
        "founder_search_settings",
        ["next_run_at"],
        postgresql_where=sa.text("next_run_at IS NOT NULL"),
    )
    op.create_table(
        "founder_alerts",
        _uuid("id", server_default=sa.text("gen_random_uuid()")),
        _uuid("user_id"),
        _uuid("goal_id"),
        _uuid("product_id"),
        _uuid("run_id"),
        sa.Column("found", sa.Integer(), nullable=False),
        sa.Column("names", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        _now("created_at"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["goal_id"], ["goals.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["product_id"], ["founder_products.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["pipeline_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "founder_alerts_user_goal_idx", "founder_alerts", ["user_id", "goal_id", "created_at"]
    )
    op.create_index("founder_alerts_run_key", "founder_alerts", ["run_id"], unique=True)


def downgrade() -> None:
    op.drop_table("founder_alerts")
    op.drop_table("founder_search_settings")
