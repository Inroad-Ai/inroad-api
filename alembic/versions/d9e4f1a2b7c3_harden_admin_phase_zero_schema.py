"""harden admin phase zero schema

Revision ID: d9e4f1a2b7c3
Revises: c6a1d4e9f0b2
Create Date: 2026-10-28 18:30:00.000000
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d9e4f1a2b7c3"
down_revision: str | Sequence[str] | None = "c6a1d4e9f0b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")


def _revoke_audit_mutation_privileges() -> None:
    """Protect audit rows for the configured non-owner runtime DB role.

    The production migration account must own the table and be distinct from
    the application role. Local development leaves the setting empty because
    its single role both migrates and runs the application.
    """
    role = os.getenv("INROAD_ADMIN_DB_ROLE", "")
    if not role:
        return
    if not _ROLE_NAME.fullmatch(role):
        raise ValueError("INROAD_ADMIN_DB_ROLE is not a valid PostgreSQL role name")
    quoted = role.replace('"', '""')
    op.execute(f'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE admin_audit_events FROM "{quoted}"')


def upgrade() -> None:
    op.add_column(
        "admin_users",
        sa.Column("name", sa.Text(), server_default="Unknown administrator", nullable=False),
    )
    op.alter_column("admin_users", "name", server_default=None)
    op.add_column("admin_users", sa.Column("created_by", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_admin_users_created_by", "admin_users", "admin_users", ["created_by"], ["id"]
    )
    op.add_column(
        "admin_users", sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.alter_column("admin_users", "status", server_default="active")

    op.add_column(
        "admin_sessions", sa.Column("ip_hash", sa.Text(), server_default="", nullable=False)
    )
    op.add_column(
        "admin_sessions",
        sa.Column("user_agent", sa.String(length=300), server_default="", nullable=False),
    )
    op.alter_column("admin_sessions", "ip_hash", server_default=None)
    op.alter_column("admin_sessions", "user_agent", server_default=None)

    op.add_column("admin_audit_events", sa.Column("target_type", sa.Text(), nullable=True))
    op.add_column("admin_audit_events", sa.Column("target_id", sa.Text(), nullable=True))
    op.add_column("admin_audit_events", sa.Column("note", sa.String(length=500), nullable=True))
    op.add_column(
        "admin_audit_events",
        sa.Column("outcome", sa.Text(), server_default="succeeded", nullable=False),
    )
    op.add_column("admin_audit_events", sa.Column("request_id", sa.Text(), nullable=True))
    op.alter_column(
        "admin_audit_events",
        "details",
        existing_type=sa.JSON(),
        type_=postgresql.JSONB(),
        postgresql_using="details::jsonb",
        existing_nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    )
    op.create_check_constraint(
        "ck_admin_audit_events_outcome",
        "admin_audit_events",
        "outcome IN ('succeeded', 'failed', 'refused')",
    )
    # Refused sign-ins are system events: there is no approved administrator
    # to reference yet. All successful/failed privileged actions require one.
    op.create_check_constraint(
        "ck_admin_audit_events_actor_or_refused",
        "admin_audit_events",
        "admin_user_id IS NOT NULL OR outcome = 'refused'",
    )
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
    ):
        op.drop_index(index, table_name="admin_audit_events")
    op.drop_constraint("ck_admin_audit_events_actor_or_refused", "admin_audit_events")
    op.drop_constraint("ck_admin_audit_events_outcome", "admin_audit_events")
    op.alter_column(
        "admin_audit_events",
        "details",
        existing_type=postgresql.JSONB(),
        type_=sa.JSON(),
        postgresql_using="details::json",
        existing_nullable=False,
        server_default=sa.text("'{}'::json"),
    )
    op.drop_column("admin_audit_events", "request_id")
    op.drop_column("admin_audit_events", "outcome")
    op.drop_column("admin_audit_events", "note")
    op.drop_column("admin_audit_events", "target_id")
    op.drop_column("admin_audit_events", "target_type")

    op.drop_column("admin_sessions", "user_agent")
    op.drop_column("admin_sessions", "ip_hash")

    op.alter_column("admin_users", "status", server_default=None)
    op.drop_column("admin_users", "last_login_at")
    op.drop_constraint("fk_admin_users_created_by", "admin_users", type_="foreignkey")
    op.drop_column("admin_users", "created_by")
    op.drop_column("admin_users", "name")
