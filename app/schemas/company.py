"""Response and query shapes for the companies endpoints."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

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
    # from_attributes so the /api/v2 stack can validate a Company ORM row
    # directly. The Supabase-era path still validates dicts, which keeps
    # working either way.
    model_config = ConfigDict(from_attributes=True)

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
    # Doubles as "last researched": every research run touches its company row.
    updated_at: datetime


class CompanyListResponse(BaseModel):
    items: list[CompanyOut]
    page: int
    page_size: int
    total: int


class ResearchRunSummary(BaseModel):
    """One research_runs row without its raw_response, for the history list."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: datetime
    partial: bool
    from_cache: bool
    elapsed_ms: int


class CompanyDetail(CompanyOut):
    latest_research: Optional[CompanyDossier] = None
    research_run_count: int = 0
    recent_research_runs: list[ResearchRunSummary] = Field(default_factory=list)


class CreateOrUpdateCompany(BaseModel):
    dossier: CompanyDossier


class CompanyUpdate(BaseModel):
    """Stage changes go through PATCH /companies/{id}/stage, not here."""

    notes: Optional[str] = None


class StageUpdate(BaseModel):
    stage: CompanyStage


class WeeklyCompanyCount(BaseModel):
    week_start: date
    count: int


class OverviewStats(BaseModel):
    total_companies: int
    by_stage: dict[str, int]
    contacted_window_days: int
    contacted_within_window: int
    # Same length, immediately prior, so the UI can show a delta.
    contacted_within_prior_window: int
    # Oldest first, zero-filled so the chart has no gaps.
    companies_by_week: list[WeeklyCompanyCount]
