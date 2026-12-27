"""Meetings, replies and the derived conversation state."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from app.pipelines.meet_people.schemas.sourcing import web_url

Conversation = Literal["none", "written", "sent", "answered", "call_booked", "met"]
MeetingStatus = Literal["planned", "done"]

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Who = Literal["you", "them"]

MAX_CHECKLIST = 4
MAX_REMEMBER = 5


class Promise(BaseModel):
    text: Line
    done: bool = False
    # Who said they would do it.
    by: Who = "you"
    due: date | None = None


class Remember(BaseModel):
    title: Line
    detail: str | None = Field(default=None, max_length=300)


class ChecklistItem(BaseModel):
    text: Line
    done: bool = False


class PrepLine(BaseModel):
    text: str
    source: str | None = None


class PrepQuestion(BaseModel):
    question: str
    answer: str | None = None
    # Where the answer comes from, in plain words.
    source: str | None = None


class Prep(BaseModel):
    aim: str
    say: list[PrepLine] = Field(default_factory=list)
    they_may_ask: list[PrepQuestion] = Field(default_factory=list)
    checklist: list[ChecklistItem] = Field(default_factory=list)
    made_at: datetime


class PrepIn(BaseModel):
    """What the user changes on a preparation. Only what is sent changes."""

    model_config = ConfigDict(extra="forbid")

    aim: Line | None = None
    checklist: list[ChecklistItem] | None = Field(default=None, max_length=MAX_CHECKLIST)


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
    quote: str | None = None
    remember: list[Remember] = Field(default_factory=list)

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


class SummaryPromise(BaseModel):
    text: str
    by: Who = "you"
    due: date | None = None


class Summary(BaseModel):
    promises: list[SummaryPromise] = Field(default_factory=list)
    next_step: str | None = None
    quote: str | None = None
    remember: list[Remember] = Field(default_factory=list)


class OutcomeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: str = Field(default="", max_length=2000)
    promises: list[Promise] = Field(default_factory=list, max_length=20)
    next_step: str | None = Field(default=None, max_length=300)
    # Left out, the saved ones are kept.
    quote: str | None = Field(default=None, max_length=300)
    remember: list[Remember] | None = Field(default=None, max_length=MAX_REMEMBER)


class ReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    their_message: str = Field(min_length=1, max_length=5000)
    wish: str | None = Field(default=None, max_length=300)


class Reply(BaseModel):
    text: str


class Answer(BaseModel):
    """What they answered, as the user pasted it, and the reply to it."""

    model_config = ConfigDict(from_attributes=True)

    their_text: str
    received_at: datetime
    draft: str | None = None


class AnswerIn(BaseModel):
    """Only what is sent changes. An empty draft removes it."""

    model_config = ConfigDict(extra="forbid")

    their_text: str | None = Field(default=None, min_length=1, max_length=5000)
    draft: str | None = Field(default=None, max_length=5000)


class NotNow(BaseModel):
    since: datetime
    ask_again_on: date | None = None


class NotNowIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ask_again_on: date | None = None


class MessageChangeIn(BaseModel):
    """One of the two: a sound, or their own words for what to change."""

    model_config = ConfigDict(extra="forbid")

    sound: Literal["shorter", "warmer"] | None = None
    instruction: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _one(self) -> MessageChangeIn:
        self.instruction = (self.instruction or "").strip() or None
        if (self.sound is None) == (self.instruction is None):
            # Not ValueError: the app's 422 handler cannot serialise one.
            raise PydanticCustomError("one_change", "Send a sound or an instruction, not both")
        return self
