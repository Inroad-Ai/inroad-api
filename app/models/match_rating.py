from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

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
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

VERDICT_VALUES = ("up", "down")
REASON_VALUES = (
    "wrong_stack",
    "wrong_location",
    "too_senior",
    "too_junior",
    "wrong_role",
    "not_this_company",
)
LEVEL_VALUES = ("junior", "mid", "senior", "staff")


class MatchRating(Base):
    """A user's verdict on a company (role_key '') or one of its open roles,
    with the role's facts as they were when rated: the posting can close or
    change, the lesson should not."""

    __tablename__ = "match_ratings"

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
    role_key: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    role_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    role_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    verdict: Mapped[str] = mapped_column(Text, nullable=False)
    reasons: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    family: Mapped[str | None] = mapped_column(Text, nullable=True)
    skills: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    country: Mapped[str | None] = mapped_column(Text, nullable=True)
    workplace: Mapped[str | None] = mapped_column(Text, nullable=True)
    level: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("match_ratings_user_goal_idx", "user_id", "goal_id"),
        UniqueConstraint(
            "user_id", "goal_id", "company_id", "role_key", name="match_ratings_user_goal_role_key"
        ),
        CheckConstraint(in_list("verdict", VERDICT_VALUES), name="match_ratings_verdict_check"),
        CheckConstraint(
            f"level is null or {in_list('level', LEVEL_VALUES)}", name="match_ratings_level_check"
        ),
        CheckConstraint(
            "reasons <@ array[" + ", ".join(f"'{r}'" for r in REASON_VALUES) + "]::text[]",
            name="match_ratings_reasons_check",
        ),
    )


class RatingSync(Base):
    """What inroad-intelligence last learned from a user's ratings, and the
    hash of the set it learned it from. No foreign key to users on purpose,
    like opportunity_snapshots: a deleted account's copy there must be
    cleared by the sync."""

    __tablename__ = "rating_syncs"

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    ratings_hash: Mapped[str] = mapped_column(Text, nullable=False)
    preferences: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
