"""add the complete Phase 0 admin foundation schema

Revision ID: c6a1d4e9f0b2
Revises: a7d2e9f3c641
Create Date: 2026-10-28 12:00:00.000000
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c6a1d4e9f0b2"
down_revision: str | Sequence[str] | None = "a7d2e9f3c641"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")


def _revoke_audit_mutation_privileges() -> None:
    """Make audit rows append-only for the configured runtime database role."""
    role = os.getenv("INROAD_ADMIN_DB_ROLE", "")
    if not role:
        return
    if not _ROLE_NAME.fullmatch(role):
        raise ValueError("INROAD_ADMIN_DB_ROLE is not a valid PostgreSQL role name")
    quoted_role = role.replace('"', '""')
    op.execute(
        f'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE admin_audit_events FROM "{quoted_role}"'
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


def downgrade() -> None:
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
