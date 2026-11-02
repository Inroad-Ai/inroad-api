from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.core.admin_audit import AdminReason


class AdminGlobalCompanyItem(BaseModel):
    domain: str
    saved_by_count: int
    last_research_at: datetime | None


class AdminGlobalCompanyPage(BaseModel):
    items: list[AdminGlobalCompanyItem]
    next_cursor: str | None = None


class AdminGlobalCompanyDetail(AdminGlobalCompanyItem):
    sourcing: dict | None = None


class AdminQueuedAction(BaseModel):
    status: str
    request_id: str | None = None


class AdminSourceActionIn(BaseModel):
    reason: AdminReason
    note: str | None = None
    confirm: str | None = None


class AdminPeerPayload(BaseModel):
    data: dict | list


class AdminSourcingStats(BaseModel):
    runs: dict[str, dict[str, int]]
    sources_paused: int
    olostep_requests: int = 0
    extraction_llm_calls: int = 0
    extraction_input_tokens: int = 0
    extraction_output_tokens: int = 0
    cache_hit_rate: float = 0.0


class AdminSourcingSource(BaseModel):
    id: UUID
    domain: str
    provider: str
    source_key: str
    kind: str
    last_fetched_at: datetime | None
    last_fetch_outcome: str | None
    consecutive_failures: int


class AdminSourcingSourcePage(BaseModel):
    items: list[AdminSourcingSource]
    provider_rollup: dict[str, int]
    next_cursor: str | None = None


class AdminIntelligenceStats(BaseModel):
    opted_in_profiles: int
    matches_created_today: int
    signals_ingested_today: int
