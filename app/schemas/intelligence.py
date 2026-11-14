"""inroad-intelligence's opportunity contract, as this service reads it
(inroad-docs docs/architecture/opportunity-feed.md section 3)."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class IntelligenceProfile(BaseModel):
    """Everything about a user that crosses to intelligence. Nothing else
    may be added without changing the documented contract."""

    target_roles: list[str] = Field(max_length=10)
    skills: list[str] = Field(max_length=50)
    location: str | None
    work_preference: list[str]
    followed_domains: list[str] = Field(max_length=500)
    years_experience: float | None = None
    excluded_countries: list[str] = Field(default_factory=list, max_length=300)


class IntelligenceEvidence(BaseModel):
    model_config = ConfigDict(extra="ignore")

    signal_id: UUID
    signal_type: str
    title: str
    url: str
    happened_on: date


class IntelligenceMatch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    match_id: UUID
    user_id: UUID
    signal_id: UUID
    domain: str
    kind: str
    signal_type: str
    provider: str
    title: str
    url: str
    excerpt: str | None = None
    event_start: date | None = None
    score: float
    reasons: list[str]
    intent: float | None = None
    evidence: list[IntelligenceEvidence] = Field(default_factory=list, max_length=20)
    created_at: datetime


class IntelligenceMatchPage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[IntelligenceMatch]
    next_cursor: str | None = None


class IntelligenceRating(BaseModel):
    """One rating as it crosses: the rated role's facts and the verdict,
    never the profile it was rated against."""

    rating_key: str
    verdict: str
    reasons: list[str]
    domain: str
    family: str | None
    skills: list[str] = Field(max_length=25)
    country: str | None
    workplace: str | None
    level: str | None
    rated_at: datetime


class IntelligenceRatings(BaseModel):
    ratings: list[IntelligenceRating] = Field(max_length=2000)


class IntelligenceLearned(BaseModel):
    model_config = ConfigDict(extra="ignore")

    value: str
    evidence: int


class IntelligencePreferences(BaseModel):
    model_config = ConfigDict(extra="ignore")

    avoid_domains: list[str] = Field(default_factory=list)
    avoid_skills: list[IntelligenceLearned] = Field(default_factory=list)
    avoid_families: list[IntelligenceLearned] = Field(default_factory=list)
    avoid_countries: list[IntelligenceLearned] = Field(default_factory=list)
    avoid_workplaces: list[IntelligenceLearned] = Field(default_factory=list)
    prefer_families: list[IntelligenceLearned] = Field(default_factory=list)
    prefer_skills: list[IntelligenceLearned] = Field(default_factory=list)
    level_shift: int = 0
    ratings: int = 0
    rated_down: int = 0
