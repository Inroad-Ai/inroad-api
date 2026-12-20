from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.pipelines.job_seeker.core.questions import Background, QuestionKind
from app.pipelines.job_seeker.core.readiness import Level, Tier
from app.schemas.profile import (
    MAX_SPECIALTIES,
    RegionOption,
    ShiftOption,
    WorkPreferenceOption,
    anywhere_stands_alone,
    clean_texts,
    known_places,
)
from app.services.career_fields import BY_KEY, Proof

MAX_ROLES = 4
MAX_SKILLS = 15
MAX_YEARS = 60
MAX_CREDENTIALS = 5


class GapOut(BaseModel):
    key: str
    action: str
    tier: Tier
    points: int
    text: str


class OptionOut(BaseModel):
    value: str
    label: str


class FieldOut(BaseModel):
    key: str
    label: str
    # chosen: the person picked it. detected: read from their job titles.
    source: Literal["chosen", "detected"]
    specialties: list[str]
    asks_shifts: bool
    proof: Proof


class QuestionOut(BaseModel):
    id: str
    kind: QuestionKind
    prompt: str
    fills: list[str]
    required: bool
    suggestions: list[str] = Field(default_factory=list)
    options: list[OptionOut] = Field(default_factory=list)
    placeholder: str | None = None
    where_hint: str | None = None


class ReadinessOut(BaseModel):
    score: int = Field(ge=0, le=100)
    level: Level
    ready_to_search: bool
    # What we already know about the person: it decides how the questions are asked.
    background: Background
    gaps: list[GapOut]
    # The few gaps worth fixing first, each with the profile action that fixes it.
    next_actions: list[GapOut]
    # At most three, in the order to ask them. Empty when nothing is missing.
    questions: list[QuestionOut]
    # None when no job title names a field and the person has not picked one.
    field: FieldOut | None = None
    field_options: list[OptionOut] = Field(default_factory=list)
    shift_options: list[OptionOut] = Field(default_factory=list)


class WhereAnswer(BaseModel):
    location: str | None = Field(default=None, max_length=200)
    work_preference: list[WorkPreferenceOption] = Field(min_length=1)
    regions: list[RegionOption] = Field(default_factory=list, max_length=9)

    @field_validator("location")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("regions")
    @classmethod
    def _anywhere_stands_alone(cls, values: list[RegionOption]) -> list[RegionOption]:
        return anywhere_stands_alone(values)


class CredentialAnswer(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    where: str | None = Field(default=None, max_length=80)

    @field_validator("name", "where")
    @classmethod
    def _trim(cls, value: str | None) -> str | None:
        return " ".join(value.split()) or None if value is not None else None


class QuestionAnswers(BaseModel):
    """Only the answers the person gave; an omitted one leaves the profile as
    it is. Every field is checked as the profile form checks it."""

    roles: list[str] | None = Field(default=None, min_length=1)
    where: WhereAnswer | None = None
    years: float | None = Field(default=None, ge=0, le=MAX_YEARS)
    skills: list[str] | None = None
    excluded_places: list[str] | None = Field(default=None, max_length=60)
    # A key from field_options; null goes back to detecting the field.
    field: str | None = None
    credentials: list[CredentialAnswer] | None = Field(default=None, max_length=MAX_CREDENTIALS)
    specialties: list[str] | None = None
    shifts: list[ShiftOption] | None = None
    portfolio_url: str | None = Field(default=None, max_length=500)

    @field_validator("field")
    @classmethod
    def _field(cls, value: str | None) -> str | None:
        if value is not None and value not in BY_KEY:
            raise ValueError("unknown field")
        return value

    @field_validator("credentials")
    @classmethod
    def _credentials(cls, values: list[CredentialAnswer] | None) -> list[CredentialAnswer] | None:
        if values is None:
            return None
        kept = [v for v in values if v.name]
        if not kept:
            raise ValueError("add at least one licence or certificate")
        return kept

    @field_validator("specialties")
    @classmethod
    def _specialties(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return clean_texts(values, max_chars=60, limit=MAX_SPECIALTIES)

    @field_validator("shifts")
    @classmethod
    def _shifts(cls, values: list[ShiftOption] | None) -> list[ShiftOption] | None:
        return None if values is None else list(dict.fromkeys(values))

    @field_validator("portfolio_url")
    @classmethod
    def _portfolio(cls, value: str | None) -> str | None:
        text = (value or "").strip()
        if not text:
            return None
        if "://" not in text:
            text = f"https://{text}"
        if not text.lower().startswith(("https://", "http://")) or " " in text:
            raise ValueError("must be a web link")
        return text

    @field_validator("roles")
    @classmethod
    def _roles(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return clean_texts(values, max_chars=80, limit=MAX_ROLES)

    @field_validator("skills")
    @classmethod
    def _skills(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return clean_texts(values, max_chars=40, limit=MAX_SKILLS)

    @field_validator("excluded_places")
    @classmethod
    def _places(cls, values: list[str] | None) -> list[str] | None:
        return known_places(values)
