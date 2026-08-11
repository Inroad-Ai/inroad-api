"""Response and query shapes for the companies endpoints."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.dossier import CompanyDossier


class CompanyStage(str, Enum):
    researched = "researched"
    contacted = "contacted"
    responded = "responded"
    interviewing = "interviewing"
    closed = "closed"
    rejected = "rejected"


class CompanySort(str, Enum):
    updated_desc = "updated_desc"
    updated_asc = "updated_asc"
    created_desc = "created_desc"
    created_asc = "created_asc"
    domain_asc = "domain_asc"
    domain_desc = "domain_desc"


class CompanyOut(BaseModel):
    id: UUID
    domain: str
    homepage_url: Optional[str] = None
    homepage_title: Optional[str] = None
    homepage_description: Optional[str] = None
    is_hiring: Optional[bool] = None
    # None means "could not determine", distinct from 0. Never coerce.
    open_roles: Optional[int] = None
    hiring_source: Optional[str] = None
    careers_url: Optional[str] = None
    sample_roles: list[str] = Field(default_factory=list)
    stage: CompanyStage
    contacted_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: datetime
    # Doubles as "last researched": every research run touches the company
    # row it belongs to, so this tracks the same moment as the newest
    # research_runs.created_at without a per-row join on the list endpoint.
    updated_at: datetime


class CompanyListResponse(BaseModel):
    items: list[CompanyOut]
    page: int
    page_size: int
    total: int


class ResearchRunSummary(BaseModel):
    """One research_runs row without its raw_response - for the profile
    page's run history list, where showing the full dossier per row would be
    wasteful. The most recent run's full dossier is exposed separately as
    CompanyDetail.latest_research."""

    id: UUID
    created_at: datetime
    partial: bool
    from_cache: bool
    elapsed_ms: int


class CompanyDetail(CompanyOut):
    """Full company profile: the row itself, plus its most recent research
    result and a short history of prior runs."""

    latest_research: Optional[CompanyDossier] = None
    research_run_count: int = 0
    recent_research_runs: list[ResearchRunSummary] = Field(default_factory=list)


class CreateOrUpdateCompany(BaseModel):
    """Body for POST /companies: saves a research result the caller already
    has (typically from a prior POST /companies/research call) into the
    pipeline. Not used for general edits - see CompanyUpdate - because saving
    always requires a full dossier and general edits never do; folding both
    into one model would make every field optional and lose that
    distinction, the same reasoning that keeps stage transitions out of the
    general update endpoint."""

    dossier: CompanyDossier


class CompanyUpdate(BaseModel):
    """Body for PATCH /companies/{id}: general field edits. Notes only for
    now - stage changes go through PATCH /companies/{id}/stage instead,
    since that's where contacted_at logic lives and it deserves its own
    explicit path."""

    notes: Optional[str] = None


class StageUpdate(BaseModel):
    stage: CompanyStage


class WeeklyCompanyCount(BaseModel):
    """One point on the "companies added over time" chart: the Monday that
    starts the week, and how many companies were created in it."""

    week_start: date
    count: int


class OverviewStats(BaseModel):
    total_companies: int
    by_stage: dict[str, int]
    contacted_window_days: int
    contacted_within_window: int
    # Same window length, immediately prior - lets the Overview page show a
    # delta ("+3 vs last 30 days") instead of a bare count.
    contacted_within_prior_window: int
    # Trailing weeks up to and including the current one, oldest first,
    # zero-filled so the chart has no gaps. Capped at WEEKLY_TREND_WEEKS in
    # the service - a UI display window, not something callers tune.
    companies_by_week: list[WeeklyCompanyCount]
