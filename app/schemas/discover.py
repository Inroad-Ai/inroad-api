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


class DiscoverQueryResultsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9-]*$")
    limit: int | None = Field(default=None, ge=1, le=50)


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


class DiscoverQueryResultsOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    personalized: bool
    applied_filters: dict[str, FilterValue]
    ignored_filters: list[str]
    matched: int
    truncated: bool
    items: list[DiscoverResultItem]
