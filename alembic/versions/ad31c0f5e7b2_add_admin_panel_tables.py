"""admin panel: staff sign-in, audit trail, operations, pauses, exports, job runs

Revision ID: ad31c0f5e7b2
Revises: d3b8f1e64a97
Create Date: 2026-12-28 12:00:00.000000
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.core.settings import settings

revision: str = "ad31c0f5e7b2"
down_revision: str | Sequence[str] | None = "d3b8f1e64a97"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")


def _revoke_audit_mutation_privileges() -> None:
    """Make audit rows append-only for the configured runtime database role."""
    role = settings.admin_db_role
    if not role:
        return
    if not _ROLE_NAME.fullmatch(role):
        raise ValueError("INROAD_ADMIN_DB_ROLE is not a valid PostgreSQL role name")
    op.execute(
        f'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE admin_audit_events FROM "{role}"'
    )


def upgrade() -> None:
    op.create_table(
        "admin_users",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="active", nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("role IN ('viewer', 'support', 'operator', 'owner')"),
        sa.CheckConstraint("status IN ('active', 'disabled')"),
        sa.ForeignKeyConstraint(["created_by"], ["admin_users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_admin_users_email", "admin_users", ["email"])

    op.create_table(
        "admin_sessions",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("admin_user_id", sa.UUID(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("user_agent", sa.String(length=300), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["admin_user_id"], ["admin_users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_admin_sessions_admin_user_id", "admin_sessions", ["admin_user_id"])
    op.create_index("ix_admin_sessions_expires_at", "admin_sessions", ["expires_at"])

    op.create_table(
        "admin_login_codes",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("admin_user_id", sa.UUID(), nullable=False),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["admin_user_id"], ["admin_users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code_hash"),
    )
    op.create_index("ix_admin_login_codes_admin_user_id", "admin_login_codes", ["admin_user_id"])
    op.create_index("ix_admin_login_codes_expires_at", "admin_login_codes", ["expires_at"])

    op.create_table(
        "admin_audit_events",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("admin_user_id", sa.UUID(), nullable=True),
        # No target-user FK: audit history must survive account deletion.
        sa.Column("target_user_id", sa.UUID(), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=True),
        sa.Column("target_id", sa.Text(), nullable=True),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("outcome", sa.Text(), server_default="succeeded", nullable=False),
        sa.Column(
            "details", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("request_id", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["admin_user_id"], ["admin_users.id"], ondelete="RESTRICT"),
        sa.CheckConstraint(
            "outcome IN ('succeeded', 'failed', 'refused')",
            name="ck_admin_audit_events_outcome",
        ),
        sa.CheckConstraint(
            "admin_user_id IS NOT NULL OR outcome = 'refused'",
            name="ck_admin_audit_events_actor_or_refused",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_admin_audit_events_admin_user_id", "admin_audit_events", ["admin_user_id"])
    op.create_index(
        "ix_admin_audit_events_target_user_id", "admin_audit_events", ["target_user_id"]
    )
    op.create_index("ix_admin_audit_events_action", "admin_audit_events", ["action"])
    op.create_index("ix_admin_audit_events_created_at", "admin_audit_events", ["created_at"])
    op.create_index(
        "ix_admin_audit_events_created_id_desc",
        "admin_audit_events",
        [sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "ix_admin_audit_events_target_user_created_desc",
        "admin_audit_events",
        ["target_user_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_admin_audit_events_admin_user_created_desc",
        "admin_audit_events",
        ["admin_user_id", sa.text("created_at DESC")],
    )
    _revoke_audit_mutation_privileges()

    op.add_column("users", sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True))
    # Overview counts read users, runs and sends by time.
    op.execute("CREATE INDEX IF NOT EXISTS ix_users_created_at ON users (created_at)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_pipeline_runs_created_at ON pipeline_runs (created_at)"
    )

    op.create_table(
        "admin_operations",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="queued", nullable=False),
        sa.Column("admin_user_id", sa.UUID(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("target_user_id", sa.UUID(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("case_reference", sa.Text(), nullable=True),
        sa.Column("progress", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("safe_error", sa.Text(), nullable=True),
        sa.Column("audit_event_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_admin_operations_status",
        ),
        sa.ForeignKeyConstraint(["admin_user_id"], ["admin_users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("admin_user_id", "idempotency_key", name="uq_admin_operations_key"),
    )
    op.create_index("ix_admin_operations_created_at", "admin_operations", ["created_at"])

    op.create_table(
        "admin_outreach_pauses",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        # NULL user_id pauses every account's future sends.
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("case_reference", sa.Text(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lifted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lifted_by", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["admin_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["lifted_by"], ["admin_users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_admin_outreach_pauses_expires_at", "admin_outreach_pauses", ["expires_at"])

    op.create_table(
        "admin_exports",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("redeemed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["admin_users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )

    op.create_table(
        "job_runs",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("service", sa.Text(), nullable=False),
        sa.Column("function", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Text(), nullable=False),
        sa.Column("job_try", sa.Integer(), server_default="1", nullable=False),
        sa.Column("is_cron", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.Text(), server_default="running", nullable=False),
        sa.Column("enqueued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("summary", postgresql.JSONB(), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'unknown')", name="ck_job_runs_status"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    # Fixed-id crons reuse one job id on every run, so a run is its own row.
    op.create_index("ix_job_runs_job_id", "job_runs", ["job_id", sa.text("started_at DESC")])
    op.create_index("ix_job_runs_function_started", "job_runs", ["function", sa.text("started_at DESC")])
    op.create_index("ix_job_runs_started", "job_runs", [sa.text("started_at DESC")])


def downgrade() -> None:
    op.drop_table("job_runs")
    op.drop_table("admin_exports")
    op.drop_table("admin_outreach_pauses")
    op.drop_table("admin_operations")
    op.execute("DROP INDEX IF EXISTS ix_pipeline_runs_created_at")
    op.execute("DROP INDEX IF EXISTS ix_users_created_at")
    op.drop_column("users", "disabled_at")
    for index in (
        "ix_admin_audit_events_admin_user_created_desc",
        "ix_admin_audit_events_target_user_created_desc",
        "ix_admin_audit_events_created_id_desc",
        "ix_admin_audit_events_created_at",
        "ix_admin_audit_events_action",
        "ix_admin_audit_events_target_user_id",
        "ix_admin_audit_events_admin_user_id",
    ):
        op.drop_index(index, table_name="admin_audit_events")
    op.drop_table("admin_audit_events")
    for index in ("ix_admin_login_codes_expires_at", "ix_admin_login_codes_admin_user_id"):
        op.drop_index(index, table_name="admin_login_codes")
    op.drop_table("admin_login_codes")
    for index in ("ix_admin_sessions_expires_at", "ix_admin_sessions_admin_user_id"):
        op.drop_index(index, table_name="admin_sessions")
    op.drop_table("admin_sessions")
    op.drop_index("ix_admin_users_email", table_name="admin_users")
    op.drop_table("admin_users")
