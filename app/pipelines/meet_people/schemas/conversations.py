"""Meetings, replies and the derived conversation state."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.pipelines.meet_people.schemas.sourcing import web_url

Conversation = Literal["none", "written", "sent", "answered", "call_booked", "met"]
MeetingStatus = Literal["planned", "done"]

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class Promise(BaseModel):
    text: Line
    done: bool = False


class PrepLine(BaseModel):
    text: str
    source: str | None = None


class PrepQuestion(BaseModel):
    question: str
    answer: str | None = None


class Prep(BaseModel):
    aim: str
    say: list[PrepLine] = Field(default_factory=list)
    they_may_ask: list[PrepQuestion] = Field(default_factory=list)
    made_at: datetime


class Meeting(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    person_id: UUID
    starts_at: datetime
    duration_minutes: int
    place: str | None = None
    link: str | None = None
    status: MeetingStatus
    prep: Prep | None = None
    notes: str | None = None
    promises: list[Promise] = Field(default_factory=list)
    next_step: str | None = None

    @field_validator("starts_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class MeetingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    starts_at: AwareDatetime
    duration_minutes: int = Field(default=30, ge=5, le=480)
    place: str | None = Field(default=None, max_length=200)
    link: str | None = Field(default=None, max_length=500)

    @field_validator("place")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("link")
    @classmethod
    def _web_only(cls, value: str | None) -> str | None:
        if value and value.strip() and web_url(value) is None:
            raise ValueError("Use a link that starts with https://")
        return web_url(value)


class SummaryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: Note


class Summary(BaseModel):
    promises: list[str] = Field(default_factory=list)
    next_step: str | None = None


class OutcomeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: str = Field(default="", max_length=2000)
    promises: list[Promise] = Field(default_factory=list, max_length=20)
    next_step: str | None = Field(default=None, max_length=300)


class ReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    their_message: str = Field(min_length=1, max_length=5000)
    wish: str | None = Field(default=None, max_length=300)


class Reply(BaseModel):
    text: str
