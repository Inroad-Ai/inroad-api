"""The user's introduction, choosing rules and connections for one goal."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError

from app.pipelines.meet_people.schemas.meet import CheckResult
from app.schemas.settings import WritingTone, clean_rules


class TheyMayAsk(BaseModel):
    question: str
    answer: str | None = None
    # "Your profile", "Why you want to meet them", or null with no answer.
    source: str | None = None


class Introduction(BaseModel):
    one_line: str | None = None
    two_lines: str | None = None
    half_minute: str | None = None
    # The lengths the user wrote themselves.
    edited: list[str] = Field(default_factory=list)
    made_at: datetime | None = None
    facts_changed: bool = False
    they_may_ask: list[TheyMayAsk] = Field(default_factory=list)
    you_ask: str | None = None
    you_give: str | None = None
    # False when the profile has no work, skills, summary or education yet, so
    # writing one would answer not_enough_known.
    enough_known: bool = True


class IntroductionChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    length: Literal["one_line", "two_lines", "half_minute"]
    wish: str = Field(min_length=1, max_length=300)

    @field_validator("wish")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise PydanticCustomError("blank_wish", "Say what to change")
        return value.strip()


class Proposed(BaseModel):
    """A new text to keep or drop. Nothing was saved."""

    text: str


class IntroductionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    one_line: str | None = Field(default=None, max_length=300)
    two_lines: str | None = Field(default=None, max_length=600)
    half_minute: str | None = Field(default=None, max_length=1500)
    you_ask: str | None = Field(default=None, max_length=200)
    you_give: str | None = Field(default=None, max_length=200)


class Weights(BaseModel):
    """How much each question counts when the saved people are ordered."""

    role: int = 50
    field: int = 25
    place: int = 25
    subject: int = 30
    open_to_talk: int = 10
    can_help: int = 10


class WeightsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: int | None = Field(default=None, ge=0, le=100)
    field: int | None = Field(default=None, ge=0, le=100)
    place: int | None = Field(default=None, ge=0, le=100)
    subject: int | None = Field(default=None, ge=0, le=100)
    open_to_talk: int | None = Field(default=None, ge=0, le=100)
    can_help: int | None = Field(default=None, ge=0, le=100)


class Choosing(BaseModel):
    weights: Weights
    leave_out_titles: list[str] = Field(default_factory=list)
    defaults: Weights = Field(default_factory=Weights)
    people_to_meet: int = 5


class ChoosingPreviewIn(BaseModel):
    """Choices to try. Left out, the saved ones are used."""

    model_config = ConfigDict(extra="forbid")

    weights: WeightsIn | None = None
    leave_out_titles: list[str] | None = None

    @field_validator("leave_out_titles")
    @classmethod
    def _clean(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        titles: dict[str, str] = {}
        for item in value:
            text = " ".join(item.split())[:100]
            if text:
                titles.setdefault(text.lower(), text)
        if len(titles) > 20:
            raise ValueError("At most 20 job titles")
        return list(titles.values())


class ChoosingIn(ChoosingPreviewIn):
    people_to_meet: int | None = Field(default=None, ge=1, le=50)


class PreviewSignal(BaseModel):
    """What was found about someone on one question, and what a new weight for it does."""

    key: Literal["role", "field", "place", "subject", "open_to_talk", "can_help"]
    result: CheckResult
    # How far the score moved, out of 100, because this weight changed. 0 when it did not.
    effect: float = 0.0


class PreviewPerson(BaseModel):
    person_id: UUID
    name: str
    # Places in the list, from 1: with the saved choices, then with the sent ones.
    before: int
    after: int
    rank: int | None = None
    # The score with the saved choices.
    rank_before: int | None = None
    # The saved choices leave them out and the sent ones do not.
    new_here: bool = False
    # Empty for someone who was never checked.
    signals: list[PreviewSignal] = Field(default_factory=list)


class PreviewLeftOut(BaseModel):
    person_id: UUID
    name: str
    title: str | None = None


class ChoosingPreview(BaseModel):
    people: list[PreviewPerson] = Field(default_factory=list)
    left_out: list[PreviewLeftOut] = Field(default_factory=list)


class ConnectedPerson(BaseModel):
    person_id: UUID
    name: str
    title: str | None = None
    org: str | None = None
    text: str
    yours: str
    theirs: str


class ConnectionGroup(BaseModel):
    kind: str
    label: str
    people: list[ConnectedPerson]


class ConnectionPath(BaseModel):
    to_person_id: UUID
    to_name: str
    via_person_id: UUID
    via_name: str
    text: str
    source_url: str


class UnconnectedPerson(BaseModel):
    person_id: UUID
    name: str
    title: str | None = None
    org: str | None = None


class Connections(BaseModel):
    groups: list[ConnectionGroup] = Field(default_factory=list)
    paths: list[ConnectionPath] = Field(default_factory=list)
    none: list[UnconnectedPerson] = Field(default_factory=list)


class Learned(BaseModel):
    """A sentence the user took out of a draft. `after` is what they wrote in
    its place, null when they only removed it."""

    before: str
    after: str | None = None
    times: int


class Writing(BaseModel):
    tone: WritingTone
    learned: list[Learned] = Field(default_factory=list)
    # How many saved edits these come from.
    learned_from: int = 0


class WritingPreviewIn(BaseModel):
    """Rules to try before saving them. Left out, the saved ones are used."""

    model_config = ConfigDict(extra="forbid")

    writing_rules: list[str] | None = Field(default=None, max_length=10)
    writing_tone: WritingTone | None = None
    person_id: UUID | None = None

    @field_validator("writing_rules")
    @classmethod
    def _clean_rules(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else clean_rules(value)


class WritingPreview(BaseModel):
    person_id: UUID
    name: str
    subject: str
    body: str
    words: int
