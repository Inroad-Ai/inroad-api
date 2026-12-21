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
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

CHANNEL_VALUES = ("email", "linkedin")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


class OutreachDraft(Base):
    """One draft per person per channel per sequence position: 0 is the
    initial message, 1..N are follow-ups. Re-drafting the same position
    overwrites that row rather than appending a new one - the page shows
    the current draft for each position, and keeping every superseded
    generation is a version history nothing asks for yet.
    """

    __tablename__ = "outreach_drafts"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    person_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="CASCADE"), nullable=False
    )
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    # 0 = initial message, 1..N = follow-up N. Part of the uniqueness key
    # below, since a sequence has one row per channel per position.
    sequence_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # Set on a successful send, cleared by any edit or redraft: it guards
    # against sending the same email twice, which nothing can undo.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    gmail_thread_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    gmail_message_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Why a scheduled email did not go, or why it moved; shown to the person.
    send_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set while a worker is sending it, so no other one does.
    send_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("outreach_drafts_user_goal_idx", "user_id", "goal_id"),
        UniqueConstraint(
            "person_id",
            "channel",
            "sequence_index",
            name="outreach_drafts_person_channel_sequence_key",
        ),
        CheckConstraint(_in_list("channel", CHANNEL_VALUES), name="outreach_drafts_channel_check"),
        CheckConstraint("sequence_index >= 0", name="outreach_drafts_sequence_index_check"),
        Index("outreach_drafts_user_person_idx", "user_id", "person_id"),
        Index(
            "outreach_drafts_waiting_idx",
            "scheduled_for",
            postgresql_where=text("scheduled_for IS NOT NULL AND sent_at IS NULL"),
        ),
    )
