from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

LOOKUP_STATUS_VALUES = ("pending", "found", "thin", "nothing", "failed")


class OnboardingDraft(Base):
    """One per user. `found` holds what the signup lookup read, `draft` what
    the user has confirmed or edited; only `draft` ever reaches the profile."""

    __tablename__ = "onboarding_drafts"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline_runs.id", ondelete="SET NULL"), nullable=True
    )
    lookup_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    found: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    draft: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    step: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    about: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    goal: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    journey: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The intake conversation: {card, question, result}. Null until it starts.
    intake: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    intake_turns: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint(
            in_list("lookup_status", LOOKUP_STATUS_VALUES),
            name="onboarding_drafts_lookup_status_check",
        ),
    )
