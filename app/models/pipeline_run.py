from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

PIPELINE_RUN_STATUSES = ("pending", "running", "completed", "failed")


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # Null for a user-level run (career arc parse, onboarding lookup).
    goal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goals.id", ondelete="CASCADE"), nullable=True
    )
    # Validated in code against the journey registry, not by a CHECK.
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'pending'"))
    # Part of the one-active-run key, so per-person runs can run side by side.
    subject: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    # What this run is for, e.g. an outreach run's person and sequence
    # position. None for a kind that is one per user (company_match).
    params: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # `error` is the message shown to the user; `error_code` is what a caller
    # branches on.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    # "inroad-agents" while the super agent runs it; agents finishes it.
    handed_off_to: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Null while a pending run waits for a free slot under the per-user cap.
    enqueued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            in_list("status", PIPELINE_RUN_STATUSES), name="pipeline_runs_status_check"
        ),
        Index("ix_pipeline_runs_created_at", "created_at"),
        # The idempotency check (arq job's "is one already pending/running
        # for this user+kind") is exactly this index's shape.
        Index("pipeline_runs_user_kind_status_idx", "user_id", "kind", "status"),
        Index("pipeline_runs_user_goal_kind_status_idx", "user_id", "goal_id", "kind", "status"),
        Index(
            "pipeline_runs_waiting_idx",
            "created_at",
            postgresql_where=text(
                "status = 'pending' AND enqueued_at IS NULL AND goal_id IS NOT NULL"
            ),
        ),
        # One active run per goal and kind, enforced by the database.
        Index(
            "pipeline_runs_one_active_per_goal_kind",
            "user_id",
            "goal_id",
            "kind",
            "subject",
            unique=True,
            postgresql_where=text("goal_id IS NOT NULL AND status IN ('pending', 'running')"),
        ),
    )
