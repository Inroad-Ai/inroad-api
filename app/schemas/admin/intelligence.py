from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class AdminIntelligenceStats(BaseModel):
    opted_in_profiles: int
    matches_created_today: int
    signals_ingested_today: int


class AdminFeedMatch(BaseModel):
    match_id: UUID
    domain: str
    score: float
    reasons: list[str]
    created_at: datetime


class AdminFeed(BaseModel):
    user_id: UUID
    items: list[AdminFeedMatch]
