"""Discover query cards: sourcing's catalog and intelligence's ranked results,
as the web sees them. Upstream fields we do not show are ignored."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# Intelligence accepts the same shapes: text, a number, or a list of text.
FilterValue = str | int | list[str]


class DiscoverQueryOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    slug: str
    label: str
    category: str
    filters: dict[str, FilterValue]


class ChipOut(BaseModel):
    """One Discover chip. Personalized chips have slug "p-<hash>"; starter chips
    are catalog cards and keep their sourcing slug."""

    slug: str
    label: str
    category: str
    filters: dict[str, FilterValue]
    kind: Literal["role", "location", "workplace", "region", "skill", "starter", "ai"]
    reason: str
    relevance: Literal["best", "good", "explore"]


class ChipsOut(BaseModel):
    chips: list[ChipOut]
    complete: bool
    missing_fields: list[str]


SLUG = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9-]*$")


class DiscoverQueryResultsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = SLUG
    limit: int | None = Field(default=None, ge=1, le=50)
    # Skip the saved answer and search again.
    refresh: bool = False


class ScoreBreakdown(BaseModel):
    role_score: int
    skill_score: int
    freshness_score: int
    role_detail: str
    skills_detail: str
    freshness_detail: str


class DiscoverResultItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    domain: str
    signal_id: UUID
    signal_type: str
    title: str
    url: str
    excerpt: str | None
    event_start: date | None = None
    observed_at: datetime | None = None
    score: float
    reasons: list[str]
    signal_count: int
    # Filled when the posting is known (job index, live search) or can be read.
    posting_city: str | None = None
    posting_country: str | None = None
    workplace_type: str | None = None
    seniority: str | None = None
    posting_date: date | None = None
    matched_skills: list[str] = Field(default_factory=list)
    score_breakdown: ScoreBreakdown | None = None


class AvailableFilters(BaseModel):
    """What the shown results offer to filter by, so the page needs no guess."""

    locations: list[str] = Field(default_factory=list)
    skills_found: list[str] = Field(default_factory=list)
    seniority_levels: list[str] = Field(default_factory=list)
    work_modes: list[str] = Field(default_factory=list)
    date_range_start: date | None = None
    date_range_end: date | None = None


class DiscoverQueryResultsOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    personalized: bool
    applied_filters: dict[str, FilterValue]
    ignored_filters: list[str]
    matched: int
    truncated: bool
    items: list[DiscoverResultItem]
    available_filters: AvailableFilters | None = None
    cached: bool = False
    cached_at: datetime | None = None


class LiveSearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = SLUG


class LiveSearchStarted(BaseModel):
    run_id: UUID


class LiveSearchOut(BaseModel):
    status: Literal["searching", "done", "failed", "not_found"]
    items: list[DiscoverResultItem] = Field(default_factory=list)


class SaveResultItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str = Field(min_length=3, max_length=253)
    title: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://")
    fit_score: int | None = Field(default=None, ge=0, le=100)
    fit_reasons: list[str] = Field(default_factory=list, max_length=6)


class SaveResultsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SaveResultItem] = Field(min_length=1, max_length=50)
    research: bool = False


class SaveResultsOut(BaseModel):
    saved: int
    already_saved: int
    researching: bool
