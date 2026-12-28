from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

RESULT_VALUES = ("won", "not_yet", "no")


class FounderDeal(Base):
    """What a founder said one customer decided. One per person."""

    __tablename__ = "founder_deals"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    person_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("people.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    result: Mapped[str] = mapped_column(Text, nullable=False)
    # What they agreed to, in the founder's words.
    agreed: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Why they said no, as the founder picked or typed it. Only with result "no".
    lost_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The person's stage before "won", to put back if the founder undoes it.
    previous_stage: Mapped[str] = mapped_column(Text, nullable=False)
    # Null when the customer has no saved company.
    previous_company_stage: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(in_list("result", RESULT_VALUES), name="founder_deals_result_check"),
        Index("founder_deals_user_goal_idx", "user_id", "goal_id"),
    )
