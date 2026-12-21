from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list
from app.models.person import OUTCOME_VALUES


class PersonOutcome(Base):
    """Append-only log of what happened when the user reached a person, with
    the person's source and email trust as they were at that moment, so
    outcomes can later be scored per source. Rows are never updated."""

    __tablename__ = "person_outcomes"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    person_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    source: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The status before this outcome was applied: what clearing a bounce restores.
    email_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_rank: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    contact_fallback: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    # Whether the person was the company's primary contact when this was
    # logged: what clearing a wrong_person outcome restores.
    was_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        Index("person_outcomes_user_goal_idx", "user_id", "goal_id"),
        CheckConstraint(in_list("outcome", OUTCOME_VALUES), name="person_outcomes_outcome_check"),
        Index("person_outcomes_person_idx", "person_id", "created_at"),
        Index("person_outcomes_user_idx", "user_id"),
    )
