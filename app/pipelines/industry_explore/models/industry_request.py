from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

REQUEST_OUTCOMES = ("existing", "created")


class IndustryRequest(Base):
    """An industry a person searched for in Explore, and where: their search
    history. `created` rows are the new industries this person started: at
    most MAX_NEW_PER_USER, so a hidden row still counts. Only the words and
    the area go to sourcing, never who asked."""

    __tablename__ = "explore_industry_requests"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    asked: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    # As typed, for the history list; `asked` is the lowercased key.
    words: Mapped[str | None] = mapped_column(Text, nullable=True)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_asked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Removed from the history by the person.
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A failed build asked again for this person: how often, and when last.
    retries: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    retried_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "asked", name="explore_industry_requests_user_asked_key"),
        CheckConstraint(
            in_list("outcome", REQUEST_OUTCOMES), name="explore_industry_requests_outcome_check"
        ),
        Index("explore_industry_requests_user_recent_idx", "user_id", "last_asked_at"),
    )
