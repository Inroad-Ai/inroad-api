"""Response and query shapes for the companies endpoints."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.dossier import CompanyDossier, CompanyProfile
from app.schemas.people import PersonListItem, PersonOut


class CompanyStage(StrEnum):
    researched = "researched"
    contacted = "contacted"
    responded = "responded"
    interviewing = "interviewing"
    closed = "closed"
    rejected = "rejected"


class CompanySort(StrEnum):
    updated_desc = "updated_desc"
    updated_asc = "updated_asc"
    created_desc = "created_desc"
    created_asc = "created_asc"
    domain_asc = "domain_asc"
    domain_desc = "domain_desc"


class CompanySource(StrEnum):
    job_match = "job_match"
    manual = "manual"


class CompanyOut(BaseModel):
    # from_attributes so the routers can validate a Company ORM row directly.
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    domain: str
    homepage_url: str | None = None
    homepage_title: str | None = None
    homepage_description: str | None = None
    logo_url: str | None = None
    is_hiring: bool | None = None
    # None means "could not determine", distinct from 0. Never coerce.
    open_roles: int | None = None
    hiring_source: str | None = None
    careers_url: str | None = None
    sample_roles: list[str] = Field(default_factory=list)
    # Reads from the ORM column profile_json, which stores it as a plain
    # dict; Pydantic validates that dict into CompanyProfile on the way out.
    profile: CompanyProfile | None = Field(default=None, validation_alias="profile_json")
    primary_contact_id: UUID | None = None
    # Set only when this company came from a company-match run, not manual
    # domain research - null on everything researched by URL.
    matched_role_title: str | None = None
    matched_role_url: str | None = None
    matched_posted_text: str | None = None
    stage: CompanyStage
    contacted_at: datetime | None = None
    notes: str | None = None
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
    latest_research: CompanyDossier | None = None
    research_run_count: int = 0
    recent_research_runs: list[ResearchRunSummary] = Field(default_factory=list)
    # Comes from a join on people.company_id, not an ORM column, so it's
    # populated by the service rather than validated off the Company row -
    # same "derived onto Detail" treatment as latest_research.
    people: list[PersonOut] = Field(default_factory=list)
    primary_contact: PersonOut | None = None


class PrimaryContactUpdate(BaseModel):
    person_id: UUID | None = None


class CompanyUpdate(BaseModel):
    """Stage changes go through PATCH /companies/{id}/stage, not here."""

    notes: str | None = None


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
    contacted_companies: int
    replied_companies: int
    response_rate_percent: int
    sent_outreach_count: int
    # Oldest first, zero-filled so the chart has no gaps.
    companies_by_week: list[WeeklyCompanyCount]


class OverviewActions(BaseModel):
    follow_up_after_days: int
    follow_up_companies: list[CompanyOut]
    follow_up_companies_total: int
    follow_up_people: list[PersonListItem]
    follow_up_people_total: int
    new_matches: list[CompanyOut]
    new_matches_total: int
    never_contacted: list[CompanyOut]
    never_contacted_total: int
    replies: list[PersonListItem]
    replies_total: int
