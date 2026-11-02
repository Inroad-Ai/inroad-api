"""Response and query shapes for the companies endpoints."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.dossier import CompanyDossier, CompanyProfile
from app.schemas.people import PersonOut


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


class FittingRoleOut(BaseModel):
    title: str
    url: str | None = None
    # Why it fits, e.g. "remote, open to Pakistan".
    reason: str


class SkillMatchOut(BaseModel):
    """How the person's own skills meet the role's (or the company's stack)."""

    role_title: str | None = None
    matched: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    basis: str


class RoleTeamOut(BaseModel):
    role_title: str
    department: str | None = None
    reports_to: str | None = None
    # People the company's own pages list in the role's function.
    team_size: int = 0


class CompanyDetail(CompanyOut):
    latest_research: CompanyDossier | None = None
    research_run_count: int = 0
    recent_research_runs: list[ResearchRunSummary] = Field(default_factory=list)
    # Comes from a join on people.company_id, not an ORM column, so it's
    # populated by the service rather than validated off the Company row -
    # same "derived onto Detail" treatment as latest_research.
    people: list[PersonOut] = Field(default_factory=list)
    primary_contact: PersonOut | None = None
    # Open jobs here that fit the person, by matching's rules, on read.
    fitting_roles: list[FittingRoleOut] = Field(default_factory=list)
    # What to search LinkedIn for when nobody listed fits (never fetched here).
    contact_search_title: str | None = None
    skill_match: SkillMatchOut | None = None
    role_team: RoleTeamOut | None = None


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
    # Oldest first, zero-filled so the chart has no gaps.
    companies_by_week: list[WeeklyCompanyCount]


class ResearchStatus(BaseModel):
    domain: str
    # queued | running | complete | failed
    status: str
    request_id: str | None = None
    sourcing_run_id: str | None = None
    company_id: str | None = None


class NextStepContact(BaseModel):
    person_id: UUID
    name: str
    title: str | None = None
    has_email: bool = False
    reason: str | None = None


class NextStep(BaseModel):
    """One company on the Overview's "what to do next" list."""

    company_id: UUID
    domain: str
    homepage_title: str | None = None
    logo_url: str | None = None
    stage: str
    role_title: str | None = None
    role_url: str | None = None
    fit_reason: str | None = None
    fitting_roles: int = 0
    skills_matched: int | None = None
    skills_total: int | None = None
    new_roles_30d: int = 0
    contact: NextStepContact | None = None
    # The one thing to do: "Write to Sara Ahmed", "Find a Technical Recruiter".
    action: str


class HiringPoint(BaseModel):
    company_id: UUID
    domain: str
    homepage_title: str | None = None
    # Open roles the board says were posted in the last 30 days.
    new_roles_30d: int
    open_roles: int | None = None


class SkillDemand(BaseModel):
    skill: str
    # How many of the roles that fit the person name it.
    roles: int
    have: bool


class OverviewInsights(BaseModel):
    """What the Overview shows about the person's companies, from their
    latest research."""

    next_steps: list[NextStep] = Field(default_factory=list)
    companies_considered: int = 0
    companies_with_fit: int = 0
    fitting_roles: int = 0
    contacts_ready: int = 0
    contacts_with_email: int = 0
    hiring: list[HiringPoint] = Field(default_factory=list)
    skills: list[SkillDemand] = Field(default_factory=list)
