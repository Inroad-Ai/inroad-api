from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

PIPELINE_RUN_KINDS = ("company_match", "outreach_draft", "career_arc_parse")
PIPELINE_RUN_STATUSES = ("pending", "running", "completed", "failed")


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'pending'"))
    # What this run is for, e.g. an outreach run's person and sequence
    # position. None for a kind that is one per user (company_match).
    params: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # `error` is the message shown to the user; `error_code` is what a caller
    # branches on.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(in_list("kind", PIPELINE_RUN_KINDS), name="pipeline_runs_kind_check"),
        CheckConstraint(
            in_list("status", PIPELINE_RUN_STATUSES), name="pipeline_runs_status_check"
        ),
        # The idempotency check (arq job's "is one already pending/running
        # for this user+kind") is exactly this index's shape.
        Index("pipeline_runs_user_kind_status_idx", "user_id", "kind", "status"),
        Index("ix_pipeline_runs_finished_at", "finished_at"),
    )
