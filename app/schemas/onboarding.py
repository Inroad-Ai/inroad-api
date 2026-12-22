from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field, field_validator

from app.goals.schemas import GoalOut
from app.schemas.pipeline import PipelineRunOut
from app.schemas.profile import (
    ProfileOut,
    ProfileUpsert,
    RegionOption,
    WorkPreferenceOption,
)

JourneyKey = Literal["job_seeker", "founder", "explore", "meet_people", "general"]
RowKey = Literal[
    "company", "role", "location", "linkedin", "github", "website", "youtube", "x", "threads"
]
RowSource = Literal["public", "connected", "told", "unknown"]
LookupStatus = Literal["pending", "found", "thin", "nothing", "failed"]

ROW_KEYS: tuple[str, ...] = get_args(RowKey)


class FoundRow(BaseModel):
    """One fact the lookup read. A row without a source URL never exists."""

    key: str
    value: str
    source: Literal["public", "connected"]
    source_name: str
    source_url: str
    read_at: datetime


class DraftRow(BaseModel):
    key: RowKey
    value: str | None
    source: RowSource
    source_name: str | None = None
    source_url: str | None = None
    read_at: datetime | None = None


class DraftRowIn(BaseModel):
    key: RowKey
    value: str | None = Field(default=None, max_length=500)

    @field_validator("value")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        cleaned = (value or "").strip()
        return cleaned or None


class UnderstandFields(BaseModel):
    """What the profile and the match are filled from once the person confirms."""

    target_roles: list[str]
    work_preference: list[WorkPreferenceOption]
    regions: list[RegionOption]
    location: str | None
    years_experience: int | None
    skills: list[str]


class ConfirmedAnswers(BaseModel):
    """What the person confirmed at step 3, kept so a return lands back where
    they left off. `intent` is the journey's own details."""

    fields: UnderstandFields
    intent: dict[str, Any] = Field(default_factory=dict)


class OnboardingDraftOut(BaseModel):
    lookup_status: LookupStatus
    name: str | None
    rows: list[DraftRow]
    step: int
    about: str
    goal: str
    journey: JourneyKey | None
    confirmed: ConfirmedAnswers | None = None


class OnboardingDraftIn(BaseModel):
    step: int = Field(ge=0, le=10)
    name: str | None = Field(default=None, max_length=200)
    rows: list[DraftRowIn] = Field(default_factory=list, max_length=len(ROW_KEYS))
    about: str = Field(default="", max_length=4000)
    goal: str = Field(default="", max_length=2000)
    journey: JourneyKey | None = None
    confirmed: ConfirmedAnswers | None = None


class UnderstandIn(BaseModel):
    about: str = Field(min_length=1, max_length=4000)
    goal: str = Field(default="", max_length=2000)


class UnderstandRow(BaseModel):
    label: str
    value: str
    source: Literal["told", "inferred"]


class UnderstandConfirm(BaseModel):
    label: str
    question: str
    value: str


class UnderstandOut(BaseModel):
    about: list[UnderstandRow]
    goal: list[UnderstandRow]
    confirm: UnderstandConfirm | None
    meaning: str
    suggested_journey: JourneyKey
    fields: UnderstandFields


class LinkReadIn(BaseModel):
    url: str = Field(min_length=3, max_length=300)


class LinkReadOut(BaseModel):
    """What a pasted link said, to merge into rows the person has not filled."""

    rows: list[DraftRow]
    name: str | None = None
    about: str | None = None


class OnboardingCompleteIn(BaseModel):
    """Everything onboarding finishes with, in one call."""

    journey: JourneyKey
    profile: ProfileUpsert
    # The person's goal sentence; it titles the goal.
    title: str = Field(default="", max_length=120)
    # The journey's own details (industry, who to meet), checked against the
    # journey before anything is saved.
    intent: dict[str, Any] = Field(default_factory=dict)


class OnboardingCompleteOut(BaseModel):
    profile: ProfileOut
    goal: GoalOut
    # None when the journey has no search yet, or the queue was down.
    run: PipelineRunOut | None = None
