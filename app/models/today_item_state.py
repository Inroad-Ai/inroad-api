from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

TODAY_KIND_VALUES = ("reply", "interview", "follow_up", "reach_out")


class TodayItemState(Base):
    """What the user did with one item on Today: snoozed it until a time, or
    marked it done. The items themselves are derived from companies and
    outreach on every read; this row exists only once the user acts, so a
    company with no row is simply "not handled yet"."""

    __tablename__ = "today_item_states"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    company_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("today_item_states_user_goal_idx", "user_id", "goal_id"),
        # One row per item; the unique index also serves "this user's rows".
        UniqueConstraint(
            "user_id",
            "goal_id",
            "company_id",
            "kind",
            name="today_item_states_user_goal_company_kind_key",
        ),
        CheckConstraint(in_list("kind", TODAY_KIND_VALUES), name="today_item_states_kind_check"),
        # A row records a snooze or a done, never neither.
        CheckConstraint(
            "snoozed_until is not null or done_at is not null",
            name="today_item_states_has_state_check",
        ),
    )
