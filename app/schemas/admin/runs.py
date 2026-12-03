from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.admin_audit import AdminReason
from app.schemas.admin.users import CursorPage


class AdminRunItem(BaseModel):
    id: UUID
    source: Literal["pipeline", "research"]
    user_id: UUID
    kind: str
    status: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None
    error: str | None = None
    partial: bool = False
    company_id: UUID | None = None
    company_domain: str | None = None


class AdminRunPage(CursorPage):
    items: list[AdminRunItem]


class AdminPipelineStep(BaseModel):
    id: UUID
    step_name: str
    status: str
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class AdminServiceError(BaseModel):
    category: str
    service: str
    component: str
    message: str
    error_type: str | None = None
    explanation: str | None = None
    fix: str | None = None
    fix_settings: list[str] = []


class AdminCoverageItem(BaseModel):
    category: str
    status: str
    items: int = 0
    reason: str | None = None
    fresh_until: datetime | None = None


class AdminStageTiming(BaseModel):
    stage: str
    service: str
    duration_ms: int


class AdminProviderUsage(BaseModel):
    provider: str
    operation: str
    requests: int | None = None
    retries: int | None = None
    cache_hits: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


class AdminResearchSource(BaseModel):
    url: str
    title: str | None = None
    page_type: str | None = None
    acquired_via: str | None = None


AdminSourcingStageStatus = Literal[
    "completed", "failed", "running", "pending", "not_reached", "skipped"
]


class AdminSourcingStage(BaseModel):
    key: str
    label: str
    status: AdminSourcingStageStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    stats: dict[str, int | float | bool | str | None] = {}
    warnings: list[str] = []
    notes: list[str] = []


class AdminSourcingRun(BaseModel):
    id: UUID
    domain: str
    caller_service: str
    status: str
    attempt: int
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: int | None = None
    stages: list[AdminSourcingStage] = []


class AdminResearchDiagnostics(BaseModel):
    domain: str | None = None
    research_backend: str | None = None
    researched_at: datetime | None = None
    research_reused: bool | None = None
    sourcing_run_id: str | None = None
    errors: list[AdminServiceError] = []
    partial_failures: list[str] = []
    not_collected: dict[str, str] = {}
    coverage: list[AdminCoverageItem] = []
    stage_timings: list[AdminStageTiming] = []
    provider_usage: list[AdminProviderUsage] = []
    sources: list[AdminResearchSource] = []
    sourcing_run: AdminSourcingRun | None = None
    sourcing_run_unavailable: str | None = None


class AdminRunDetail(AdminRunItem):
    pipeline_steps: list[AdminPipelineStep] = []
    elapsed_ms: int | None = None
    from_cache: bool | None = None
    research: AdminResearchDiagnostics | None = None


class AdminFailureItem(AdminRunItem):
    pass


class AdminFailurePage(CursorPage):
    items: list[AdminFailureItem]


class AdminRunActionIn(BaseModel):
    reason: AdminReason
    note: str | None = Field(default=None, max_length=500)


class AdminRunCancelIn(AdminRunActionIn):
    confirm: str = Field(min_length=3, max_length=320)


class AdminRunActionOut(BaseModel):
    run_id: UUID
    status: str
