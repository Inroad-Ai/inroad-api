"""The ranked postings intelligence returns for the Opportunities page.
Shapes mirror its response; unknown fields are ignored so intelligence can
add some without breaking this service."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class OpportunityRelevance(BaseModel):
    model_config = ConfigDict(extra="ignore")

    matched: list[str]
    missing: list[str]
    # False when the posting's text named no technology, so neither list
    # means anything and the page says the relevance is not stated.
    stated: bool


class OpportunityItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    job_id: UUID
    domain: str
    provider: str
    title: str
    url: str
    locations: list[str] = []
    country: str | None = None
    workplace_type: str | None = None
    employment_type: str | None = None
    posted_at: datetime | None = None
    first_seen_at: datetime
    score: float
    relevance: OpportunityRelevance
    place: str | None = None


class OpportunityNearMiss(BaseModel):
    model_config = ConfigDict(extra="ignore")

    job_id: UUID
    domain: str
    title: str
    url: str
    reason: str


class OpportunitiesOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[OpportunityItem]
    near_misses: list[OpportunityNearMiss] = []
    considered: int
    passed_gates: int
