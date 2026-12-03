from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.admin_audit import AdminReason


class AdminQueuedAction(BaseModel):
    status: str
    request_id: str | None = None


class AdminSourceActionIn(BaseModel):
    reason: AdminReason
    note: str | None = Field(default=None, max_length=500)
    confirm: str | None = Field(default=None, max_length=320)


class AdminOlostepTotals(BaseModel):
    runs: int = 0
    budgeted_requests: int = 0
    requests: int = 0
    cache_hits: int = 0
    cache_hit_rate: float = 0.0
    failures: int = 0
    searches: int = 0
    scrapes: int = 0
    query_searches: int = 0
    resolution_searches: int = 0
    documents_added: int = 0
    documents_replaced: int = 0
    duplicates_skipped: int = 0
    gaps_identified: int = 0
    refused_actions: int = 0


class AdminOlostepWorkload(BaseModel):
    workload: str
    runs: int = 0
    budgeted_requests: int = 0
    requests: int = 0
    cache_hits: int = 0
    failures: int = 0


class AdminOlostepPoint(BaseModel):
    bucket_start: datetime
    research_requests: int = 0
    discovery_requests: int = 0
    cache_hits: int = 0
    failures: int = 0


class AdminOlostepAnalytics(BaseModel):
    totals: AdminOlostepTotals
    by_workload: list[AdminOlostepWorkload]
    daily: list[AdminOlostepPoint]


class AdminSourcingStats(BaseModel):
    runs: dict[str, dict[str, int]]
    sources_paused: int
    olostep_requests: int = 0
    extraction_llm_calls: int = 0
    extraction_input_tokens: int = 0
    extraction_output_tokens: int = 0
    cache_hit_rate: float = 0.0
    olostep: AdminOlostepAnalytics


class AdminSourcingSource(BaseModel):
    id: UUID
    domain: str
    provider: str
    source_key: str
    kind: str
    last_fetched_at: datetime | None
    last_fetch_outcome: str | None
    consecutive_failures: int
    paused_at: datetime | None = None


class AdminSourcingSourcePage(BaseModel):
    items: list[AdminSourcingSource]
    provider_rollup: dict[str, int]
    next_cursor: str | None = None
