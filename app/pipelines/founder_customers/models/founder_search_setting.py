from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class FounderSearchSetting(Base):
    """How often one product is searched again, and whether the founder asked
    to be told when a later search finds somebody new."""

    __tablename__ = "founder_search_settings"

    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("founder_products.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    frequency: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'off'"))
    # Null when frequency is off.
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    watching: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    # The time and days the founder picked; null runs it a day or a week after the last.
    run_hour: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    run_days: Mapped[list[int] | None] = mapped_column(ARRAY(SmallInteger), nullable=True)
    run_zone: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The most companies a day the repeat searches may add; null is no limit.
    daily_limit: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    pause_when_idle: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    monday_twice: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "frequency in ('off', 'daily', 'weekly')",
            name="founder_search_settings_frequency_check",
        ),
        Index(
            "founder_search_settings_due_idx",
            "next_run_at",
            postgresql_where=text("next_run_at IS NOT NULL"),
        ),
    )


class FounderAlert(Base):
    """An in-app notice: one later search found new companies for a product the
    founder is watching."""

    __tablename__ = "founder_alerts"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("founder_products.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False
    )
    found: Mapped[int] = mapped_column(nullable=False)
    # The first few company names, for the notice's words.
    names: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("founder_alerts_user_goal_idx", "user_id", "goal_id", "created_at"),
        Index("founder_alerts_run_key", "run_id", unique=True),
    )
