"""How a founder's emails should sound, and changing how one of them sounds."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.settings import WritingTone, clean_rules


class _Rules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: list[str] | None = Field(default=None, max_length=10)
    tone: WritingTone | None = None

    @field_validator("rules")
    @classmethod
    def _clean(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else clean_rules(value)


class FounderWritingIn(_Rules):
    """Only the fields sent are changed."""

    never_friday: bool | None = None


class FounderSampleIn(_Rules):
    """Rules not saved yet, to try on an email."""


class FounderLearned(BaseModel):
    before: str
    after: str | None = None
    times: int


class FounderSample(BaseModel):
    person_id: UUID
    name: str
    # Their title and company, when known.
    role: str
    subject: str
    body: str


class FounderWritingOut(BaseModel):
    rules: list[str]
    tone: WritingTone
    never_friday: bool
    learned: list[FounderLearned]
    # How many drafts the founder changed.
    learned_from: int
    # The newest saved email of this goal, or None.
    letter: FounderSample | None = None


class FounderSoundIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The email on screen, so unsaved edits are changed too.
    body: str = Field(min_length=1, max_length=5000)
    sound: Literal["shorter", "warmer"] | None = None
    instruction: str | None = Field(default=None, max_length=300)


class FounderSoundOut(BaseModel):
    body: str
