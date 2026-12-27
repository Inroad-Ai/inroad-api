from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    SmallInteger,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

CADENCE_VALUES = ("light", "standard", "aggressive")
SENDING_MODE_VALUES = ("manual", "automatic")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


class UserSettings(Base):
    """One row per user, created on first write. Reading before that row
    exists just means the caller gets the defaults back."""

    __tablename__ = "user_settings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    follow_up_cadence: Mapped[str] = mapped_column(Text, nullable=False, server_default="standard")
    # In-app opportunity notifications. Opt-in: while false nothing about the
    # user is sent to inroad-intelligence.
    opportunity_alerts_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    # The daily review (drafts, follow-ups, news). On unless turned off; it
    # never sends without approval and only reaches people who signed in lately.
    daily_review_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    # Who decides that a drafted first message goes out: the person each time
    # (manual), or the rules in outreach_auto (automatic).
    sending_mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="manual")
    # In automatic mode, also schedule the follow-ups the governor says are due, under the
    # same rules. Off unless the person turns it on; does nothing in manual mode.
    auto_follow_ups: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    # The nightly routine: drafts for the day's best contacts at the person's
    # own hour. Opt-in; the daily limit is its standing rule.
    routine_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    routine_hour: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="21")
    timezone: Mapped[str] = mapped_column(Text, nullable=False, server_default="UTC")
    routine_daily_limit: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default="10"
    )
    routine_last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The user's own rules for how messages are written, for every journey.
    writing_rules: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # like_me, friendly, direct or formal.
    writing_tone: Mapped[str] = mapped_column(Text, nullable=False, server_default="like_me")
    # Meet people: "true" or "wrong" for each guess made about the user.
    guess_answers: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            _in_list("follow_up_cadence", CADENCE_VALUES),
            name="user_settings_follow_up_cadence_check",
        ),
        CheckConstraint(
            _in_list("sending_mode", SENDING_MODE_VALUES),
            name="user_settings_sending_mode_check",
        ),
        CheckConstraint("routine_hour between 0 and 23", name="user_settings_routine_hour_check"),
        CheckConstraint(
            "routine_daily_limit between 1 and 30", name="user_settings_routine_limit_check"
        ),
    )
