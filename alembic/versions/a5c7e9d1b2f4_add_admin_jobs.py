"""add durable admin export/delete jobs

Revision ID: a5c7e9d1b2f4
Revises: f4a9b1c2d3e4, b1c2d3e4f5a6
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "a5c7e9d1b2f4"
down_revision = ("f4a9b1c2d3e4", "b1c2d3e4f5a6")
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_jobs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("requested_by", sa.UUID(), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=True),
        sa.Column("download_token_hash", sa.String(length=64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("downloaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["requested_by"], ["admin_users.id"], ondelete="RESTRICT"),
        sa.CheckConstraint("kind IN ('export', 'delete')", name="admin_jobs_kind_check"),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')",
            name="admin_jobs_status_check",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("download_token_hash"),
    )
    op.create_index("ix_admin_jobs_user_id", "admin_jobs", ["user_id"])
    op.create_index("ix_admin_jobs_status", "admin_jobs", ["status"])


def downgrade() -> None:
    op.drop_index("ix_admin_jobs_status", table_name="admin_jobs")
    op.drop_index("ix_admin_jobs_user_id", table_name="admin_jobs")
    op.drop_table("admin_jobs")
