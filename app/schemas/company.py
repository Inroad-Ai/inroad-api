"""Response and query shapes for the companies endpoints."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.dossier import CompanyDossier, CompanyProfile, PeopleStatus
from app.schemas.job_match import JobFacts
from app.schemas.match_rating import RatingOut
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
    fit_desc = "fit_desc"
    posted_desc = "posted_desc"


class FundingRoundOut(BaseModel):
    """The company's latest funding, in plain English."""

    # e.g. "Series A, $12M", or "Raised $12M" when the round is not known.
    label: str
    announced_on: date | None = None
    # Who reported it (the index's first report); null for a profile note.
    source: str | None = None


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
    # Latest round from the funding index (under 18 months old), else the
    # profile's funding note; null when neither says anything. Filled by the
    # service, not read off the Company row.
    funding_round: FundingRoundOut | None = None
    # Reads from the ORM column profile_json, which stores it as a plain
    # dict; Pydantic validates that dict into CompanyProfile on the way out.
    profile: CompanyProfile | None = Field(default=None, validation_alias="profile_json")
    primary_contact_id: UUID | None = None
    # Set only when this company came from a company-match run, not manual
    # domain research - null on everything researched by URL.
    matched_role_title: str | None = None
    matched_role_url: str | None = None
    matched_posted_text: str | None = None
    # 0 to 100, from the matched role; null for companies added by domain.
    fit_score: int | None = None
    fit_reasons: list[str] | None = None
    # ats_proof or domain_check
    verified_via: str | None = None
    # index, ats_search, live_jobs or register
    match_source: str | None = None
    # What the opening says about itself; null on rows saved before it was kept.
    match_facts: JobFacts | None = None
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


class MatchPartOut(BaseModel):
    name: str
    detail: str
    # 0 to 1; null when it could not be checked and was left out of the score.
    value: float | None = None


class RoleMatchOut(BaseModel):
    """How well a role fits the person, 0 to 100, and from what."""

    score: int
    # strong, good or possible.
    band: str
    parts: list[MatchPartOut]
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)


class CompanyMatchOut(BaseModel):
    score: int
    band: str
    parts: list[MatchPartOut]


class FittingRoleOut(BaseModel):
    title: str
    url: str | None = None
    # What a rating names this role by.
    key: str
    match: RoleMatchOut
    # Why it fits, e.g. "remote, open to Pakistan".
    reason: str
    # When the board says it was posted; null when it does not say.
    posted_at: datetime | None = None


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


class BackerOut(BaseModel):
    """An investor whose own portfolio page lists the company."""

    name: str
    portfolio_url: str


class CompanyDetail(CompanyOut):
    latest_research: CompanyDossier | None = None
    research_run_count: int = 0
    recent_research_runs: list[ResearchRunSummary] = Field(default_factory=list)
    # Comes from a join on people.company_id, not an ORM column, so it's
    # populated by the service rather than validated off the Company row -
    # same "derived onto Detail" treatment as latest_research.
    people: list[PersonOut] = Field(default_factory=list)
    # Why `people` is empty, when it is: null until the company is researched.
    people_status: PeopleStatus | None = None
    primary_contact: PersonOut | None = None
    # Open jobs here that fit the person, by matching's rules, on read.
    fitting_roles: list[FittingRoleOut] = Field(default_factory=list)
    # Open roles posted over 90 days ago: left out of fitting_roles.
    old_roles: int = 0
    # What to search LinkedIn for when nobody listed fits (never fetched here).
    contact_search_title: str | None = None
    skill_match: SkillMatchOut | None = None
    role_team: RoleTeamOut | None = None
    # How well the company fits; null when no open role does.
    match: CompanyMatchOut | None = None
    # The person's good fit / not for me verdicts here, newest first.
    ratings: list[RatingOut] = Field(default_factory=list)
    # Investors whose portfolio page lists the company: a label, never a
    # change to the match score.
    backed_by: list[BackerOut] = Field(default_factory=list)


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


class ResearchBatchIn(BaseModel):
    domains: list[str] = Field(min_length=1, max_length=20)


class ResearchBatchOut(BaseModel):
    started: int
    skipped: list[str] = Field(default_factory=list)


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
    # Set when role_title is a fitting role the person can rate.
    role_key: str | None = None
    # The person's rating of that role, if they rated it.
    role_rating: RatingOut | None = None
    fit_reason: str | None = None
    # The company's match score and band; null when no open role fits.
    match_score: int | None = None
    match_band: str | None = None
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
