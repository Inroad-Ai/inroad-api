from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.company import NextStepContact


class TodayKind(StrEnum):
    reply = "reply"
    interview = "interview"
    follow_up = "follow_up"
    reach_out = "reach_out"


class TodayDraft(BaseModel):
    """The next message to send to the contact, as already drafted."""

    person_id: UUID
    channel: str
    sequence_index: int
    subject: str | None = None
    body: str


class TodayRole(BaseModel):
    title: str
    url: str | None = None
    fit_reason: str | None = None
    match_score: int | None = None
    match_band: str | None = None


class TodayItem(BaseModel):
    # "<kind>:<company_id>"; the same item keeps the same id between reads.
    id: str
    kind: TodayKind
    company_id: UUID
    domain: str
    homepage_title: str | None = None
    logo_url: str | None = None
    stage: str
    # Why it is here: "No reply in 9 days".
    reason: str
    # When it became actionable; follow-ups count from the last message sent.
    since: datetime
    last_contact_at: datetime | None = None
    days_since_contact: int | None = None
    role: TodayRole | None = None
    contact: NextStepContact | None = None
    draft: TodayDraft | None = None


class TodayQueue(BaseModel):
    items: list[TodayItem] = Field(default_factory=list)
    # Hidden for now by a snooze; they come back on their own.
    snoozed: int = 0


class SnoozeIn(BaseModel):
    days: int = Field(default=3, ge=1, le=30)
