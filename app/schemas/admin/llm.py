from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.schemas.admin.stats import AdminStatsRange


class AdminLLMUsageTotals(BaseModel):
    events: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    succeeded: int | None = None


class AdminLLMUsageProvider(BaseModel):
    provider: str
    model: str
    key_source: Literal["platform", "user"]
    events: int
    input_tokens: int
    output_tokens: int


class AdminLLMUsagePoint(BaseModel):
    bucket_start: datetime
    events: int
    input_tokens: int
    output_tokens: int


class AdminLLMUsageEventItem(BaseModel):
    id: UUID
    purpose: str
    provider: str
    model: str
    key_source: Literal["platform", "user"]
    input_tokens: int
    output_tokens: int
    latency_ms: int
    outcome: str
    created_at: datetime


class AdminLLMUsagePurposePoint(BaseModel):
    bucket_start: datetime
    events: int
    input_tokens: int
    output_tokens: int


class AdminLLMUsagePurpose(BaseModel):
    """One product purpose, such as resume_parse or career_arc_parse."""

    purpose: str
    events: int
    succeeded: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    users: int
    daily: list[AdminLLMUsagePurposePoint]


class AdminLLMUsageOverview(BaseModel):
    range: AdminStatsRange
    start_at: datetime
    end_at: datetime
    totals: AdminLLMUsageTotals
    by_provider: list[AdminLLMUsageProvider]
    daily: list[AdminLLMUsagePoint]
    # Every purpose with events in the range, plus the document purposes the
    # admin AI usage page always shows (zeros when nothing ran).
    by_purpose: list[AdminLLMUsagePurpose] = []
