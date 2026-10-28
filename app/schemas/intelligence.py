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
    created_at: datetime


class IntelligenceMatchPage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[IntelligenceMatch]
    next_cursor: str | None = None
