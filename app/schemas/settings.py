"""Per-user settings: follow-up cadence (how many follow-up drafts a user's
outreach sequence gets, on top of the initial message) and opportunity
alerts."""

from __future__ import annotations

from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator


class FollowUpCadence(StrEnum):
    light = "light"
    standard = "standard"
    aggressive = "aggressive"


class SendingMode(StrEnum):
    manual = "manual"
    automatic = "automatic"


# Follow-ups only; the initial draft (sequence_index 0) is not counted here.
FOLLOW_UP_COUNTS: dict[FollowUpCadence, int] = {
    FollowUpCadence.light: 1,
    FollowUpCadence.standard: 2,
    FollowUpCadence.aggressive: 3,
}


class WritingTone(StrEnum):
    like_me = "like_me"
    friendly = "friendly"
    direct = "direct"
    formal = "formal"


def clean_rules(value: list[str]) -> list[str]:
    rules = [" ".join(rule.split()) for rule in value]
    if not all(1 <= len(rule) <= 200 for rule in rules):
        raise ValueError("Each rule needs 1 to 200 characters")
    return list(dict.fromkeys(rules))


class RoutineOut(BaseModel):
    enabled: bool
    hour: int
    timezone: str
    daily_limit: int


class RoutineUpdate(BaseModel):
    """Only the fields sent are changed."""

    enabled: bool | None = None
    hour: int | None = Field(default=None, ge=0, le=23)
    timezone: str | None = Field(default=None, max_length=64)
    daily_limit: int | None = Field(default=None, ge=1, le=30)

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError("Unknown time zone, use a name like Europe/London") from None
        return value


class UserSettingsOut(BaseModel):
    follow_up_cadence: FollowUpCadence
    # Derived from FOLLOW_UP_COUNTS so the frontend never hardcodes a count
    # that could drift from the backend's own limit.
    max_sequence_index: int
    opportunity_alerts_enabled: bool
    daily_review_enabled: bool
    sending_mode: SendingMode
    auto_follow_ups: bool
    routine: RoutineOut
    writing_rules: list[str] = Field(default_factory=list)
    writing_tone: WritingTone = WritingTone.like_me


class UserSettingsUpdate(BaseModel):
    """Only the fields sent are changed."""

    follow_up_cadence: FollowUpCadence | None = None
    opportunity_alerts_enabled: bool | None = None
    daily_review_enabled: bool | None = None
    sending_mode: SendingMode | None = None
    auto_follow_ups: bool | None = None
    routine: RoutineUpdate | None = None
    writing_rules: list[str] | None = Field(default=None, max_length=10)

    writing_tone: WritingTone | None = None

    @field_validator("writing_rules")
    @classmethod
    def _clean_rules(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else clean_rules(value)
