"""Per-user settings: follow-up cadence (how many follow-up drafts a user's
outreach sequence gets, on top of the initial message) and opportunity
alerts."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class FollowUpCadence(StrEnum):
    light = "light"
    standard = "standard"
    aggressive = "aggressive"


# Follow-ups only; the initial draft (sequence_index 0) is not counted here.
FOLLOW_UP_COUNTS: dict[FollowUpCadence, int] = {
    FollowUpCadence.light: 3,
    FollowUpCadence.standard: 5,
    FollowUpCadence.aggressive: 6,
}


class UserSettingsOut(BaseModel):
    follow_up_cadence: FollowUpCadence
    # Derived from FOLLOW_UP_COUNTS so the frontend never hardcodes a count
    # that could drift from the backend's own limit.
    max_sequence_index: int
    opportunity_alerts_enabled: bool
    daily_review_enabled: bool


class UserSettingsUpdate(BaseModel):
    """Only the fields sent are changed."""

    follow_up_cadence: FollowUpCadence | None = None
    opportunity_alerts_enabled: bool | None = None
    daily_review_enabled: bool | None = None
