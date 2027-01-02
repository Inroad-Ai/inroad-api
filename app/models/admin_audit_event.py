"""Append-only record of privileged access and actions.

The target user id intentionally has no foreign key: an audit record must
survive an account deletion. Details are structural metadata only, never PII.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AdminAuditEvent(Base):
    __tablename__ = "admin_audit_events"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('succeeded', 'failed', 'refused')", name="ck_admin_audit_events_outcome"
        ),
        # A refused Google login has no approved administrator yet. Every
        # actual admin action must name its actor.
        CheckConstraint(
            "admin_user_id IS NOT NULL OR outcome = 'refused'",
            name="ck_admin_audit_events_actor_or_refused",
        ),
        Index("ix_admin_audit_events_created_id_desc", text("created_at DESC"), text("id DESC")),
        Index(
            "ix_admin_audit_events_target_user_created_desc",
            "target_user_id",
            text("created_at DESC"),
        ),
        Index(
            "ix_admin_audit_events_admin_user_created_desc",
            "admin_user_id",
            text("created_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    admin_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("admin_users.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    action: Mapped[str] = mapped_column(String, nullable=False, index=True)
    target_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(String, nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    outcome: Mapped[str] = mapped_column(Text, nullable=False, server_default="succeeded")
    details: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=dict, server_default="{}"
    )
    request_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
