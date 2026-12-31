from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

NAME_MATCH_KINDS = ("linkedin", "github", "x", "page")
NAME_MATCH_STATUSES = ("suggested", "confirmed", "refused")


class ProfileNameMatch(Base):
    """A public page found by searching for the person's name. It may be about
    someone else with that name, so it stays apart from what a proven account
    led to and does nothing until the person says it is them."""

    __tablename__ = "profile_name_matches"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # A hash of the address: all that is left of a refused page, so it is not offered again.
    url_key: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'suggested'"))
    found_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "url_key", name="profile_name_matches_user_url_key"),
        CheckConstraint(in_list("kind", NAME_MATCH_KINDS), name="profile_name_matches_kind_check"),
        CheckConstraint(
            in_list("status", NAME_MATCH_STATUSES), name="profile_name_matches_status_check"
        ),
        Index(
            "profile_name_matches_waiting_idx",
            "found_at",
            postgresql_where=text("status = 'suggested'"),
        ),
    )
