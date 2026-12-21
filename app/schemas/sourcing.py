"""inroad-sourcing's company-research contract, as this service reads it.
Stage summaries stay untyped dicts: they are sourcing's to version, and a
new field there must not break a parse here."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SourcingRunStatus(StrEnum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"


TERMINAL_STATUSES = frozenset({SourcingRunStatus.completed, SourcingRunStatus.failed})


class SourcingResearchRequest(BaseModel):
    domain: str = Field(min_length=1, max_length=253)
    # Sourcing's idempotency key: the same id always names the same run.
    request_id: str = Field(min_length=1, max_length=255)
    # Freshness reuse: sourcing returns a run of ours for the domain that is
    # in flight or completed within this many seconds. 0 forces new research
    # (an in-flight run is still reused). None: request_id semantics only.
    max_age_seconds: int | None = Field(default=None, ge=0)


class SourcingRunError(BaseModel):
    code: str
    message: str


class SourcingResearchRun(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    request_id: str
    domain: str
    status: SourcingRunStatus
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: SourcingRunError | None = None
    discovery: dict[str, Any] | None = None
    crawl: dict[str, Any] | None = None
    extraction: dict[str, Any] | None = None
    jobs: dict[str, Any] | None = None
    # True when sourcing answered with an earlier run (freshness reuse).
    reused: bool = False
    # Step by step while running ({"site": {"status": "done", "count": 8}}).
    progress: dict[str, Any] | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class SourcingSourceDocument(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    url: str
    page_type: str
    title: str | None = None
    fetched_at: datetime
    acquired_via: str = "crawler"


class SourcingEvidence(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_document_id: UUID
    source_url: str
    excerpt: str
    start_offset: int | None = None
    end_offset: int | None = None


class SourcingFact(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    fact_type: str
    identity_key: str
    value: dict[str, Any]
    extractor: str
    provider: str
    model: str
    evidence: list[SourcingEvidence] = Field(default_factory=list)


class SourcingResearchResults(BaseModel):
    model_config = ConfigDict(extra="ignore")

    run_id: UUID
    domain: str
    status: SourcingRunStatus
    completed_at: datetime | None = None
    documents: list[SourcingSourceDocument] = Field(default_factory=list)
    facts: list[SourcingFact] = Field(default_factory=list)


class SourcingCollectionRun(BaseModel):
    """A signals or people run, as both endpoints report it."""

    model_config = ConfigDict(extra="ignore")

    id: UUID
    request_id: str
    domain: str
    status: SourcingRunStatus
    collection_status: str | None = None
    attempt: int = 0
    error: SourcingRunError | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class SourcingSignalSource(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str
    publisher_host: str | None = None


class SourcingSignalEvidence(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: str
    excerpt: str | None = None


class SourcingSignal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    signal_type: str
    title: str
    description: str | None = None
    counterparty: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    dates: dict[str, Any] = Field(default_factory=dict)
    source: SourcingSignalSource
    evidence: list[SourcingSignalEvidence] = Field(default_factory=list)
    currency: dict[str, Any] = Field(default_factory=dict)


class SourcingSignalList(BaseModel):
    model_config = ConfigDict(extra="ignore")

    domain: str
    signals: list[SourcingSignal] = Field(default_factory=list)
    next_cursor: str | None = None


class SourcingPeopleEvidence(BaseModel):
    model_config = ConfigDict(extra="ignore")

    page_url: str
    excerpt: str | None = None
    observed_at: datetime | None = None


class SourcingRole(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str
    function: str | None = None
    seniority: str | None = None
    evidence: list[SourcingPeopleEvidence] = Field(default_factory=list)


class SourcingAffiliation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: str
    roles: list[SourcingRole] = Field(default_factory=list)
    evidence: list[SourcingPeopleEvidence] = Field(default_factory=list)


class SourcingChannel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: str
    value: str
    origin: str | None = None


class SourcingPerson(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    display_name: str
    affiliations: list[SourcingAffiliation] = Field(default_factory=list)
    channels: list[SourcingChannel] = Field(default_factory=list)


class SourcingPeopleCoverage(BaseModel):
    """What the last collection attempt for one provider did (sourcing's
    last_attempt_outcome: succeeded, no_sources, partial, failed, disabled)."""

    model_config = ConfigDict(extra="ignore")

    provider: str
    last_attempt_at: datetime | None = None
    last_attempt_outcome: str | None = None
    last_failure_code: str | None = None


class SourcingPeopleList(BaseModel):
    model_config = ConfigDict(extra="ignore")

    domain: str
    coverage: list[SourcingPeopleCoverage] = Field(default_factory=list)
    people: list[SourcingPerson] = Field(default_factory=list)
    # Inboxes of the company itself (info@, press@).
    company_channels: list[SourcingChannel] = Field(default_factory=list)
    next_cursor: str | None = None


# --- research dossier (schema version 2: GET /v1/company-research/{id}/dossier) ----


class DossierEvidenceV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_url: str
    excerpt: str


class DossierFactV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    fact_type: str
    value: dict[str, Any]
    verification: str = "evidence_verified"
    extractor: str = ""
    provider: str
    model: str
    evidence: list[DossierEvidenceV2] = Field(default_factory=list)


class DossierProductV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    description: str | None = None
    category: str | None = None
    url: str | None = None
    target_customer: str | None = None
    evidence: list[DossierEvidenceV2] = Field(default_factory=list)


class DossierLeaderV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    title: str | None = None
    verification: str = "named_on_company_site"
    evidence: list[DossierEvidenceV2] = Field(default_factory=list)


class DossierPostingContactV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    relation: str
    name: str | None = None
    title: str | None = None
    email: str | None = None
    excerpt: str


class DossierJobOpeningV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str
    url: str
    provider: str
    department: str | None = None
    locations: list[str] = Field(default_factory=list)
    workplace_type: str | None = None
    employment_type: str | None = None
    posted_at: datetime | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    availability: str
    country: str | None = None
    description_excerpt: str | None = None
    contacts: list[DossierPostingContactV2] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    # The posting's own words on a visa or relocation help: offered,
    # not_offered or not_stated.
    visa_sponsorship: str = "not_stated"
    relocation_support: str = "not_stated"


class DossierJobBoardV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    provider: str
    board_token: str
    discovered_from_url: str | None = None
    last_checked_at: datetime | None = None
    last_complete_scan_at: datetime | None = None


class DossierHiringV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    statements: list[DossierFactV2] = Field(default_factory=list)
    careers_pages: list[str] = Field(default_factory=list)
    boards: list[DossierJobBoardV2] = Field(default_factory=list)
    openings: list[DossierJobOpeningV2] = Field(default_factory=list)
    open_postings: int = 0
    closed_postings: int = 0
    openings_truncated: bool = False


class DossierDocumentV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str
    page_type: str
    title: str | None = None
    fetched_at: datetime
    acquired_via: str = "crawler"


class DossierCoverageV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str
    reason: str
    items: int = 0
    fresh_until: datetime | None = None


class DossierUsageV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    provider: str
    operation: str
    requests: int
    retries: int | None = None
    max_requests: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_hits: int | None = None
    source: str | None = None


class DossierFailureV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    stage: str
    code: str
    message: str


class SourcingResearchDossier(BaseModel):
    """Read with extra="ignore" everywhere: sourcing may add fields within a
    schema version. A different major version is refused by the caller."""

    model_config = ConfigDict(extra="ignore")

    schema_version: int
    run_id: UUID
    domain: str
    status: SourcingRunStatus
    requested_at: datetime
    researched_at: datetime | None = None
    company_name: str | None = None
    logo_url: str | None = None
    homepage_url: str | None = None
    overview: list[DossierFactV2] = Field(default_factory=list)
    products: list[DossierProductV2] = Field(default_factory=list)
    leadership: list[DossierLeaderV2] = Field(default_factory=list)
    engineering: list[DossierFactV2] = Field(default_factory=list)
    hiring: DossierHiringV2 = Field(default_factory=DossierHiringV2)
    documents: list[DossierDocumentV2] = Field(default_factory=list)
    coverage: dict[str, DossierCoverageV2] = Field(default_factory=dict)
    partial_failures: list[DossierFailureV2] = Field(default_factory=list)
    usage: list[DossierUsageV2] = Field(default_factory=list)


# --- company discovery (POST/GET /v1/company-discovery) -----------------------------


class SourcingDiscoveryRequest(BaseModel):
    """Structured and non-sensitive by construction: roles, a few generic
    skill terms, coarse locations and a remote flag. Never resume text."""

    request_id: str = Field(min_length=1, max_length=255)
    roles: list[str] = Field(min_length=1, max_length=4)
    keywords: list[str] = Field(default_factory=list, max_length=6)
    # The skills each role's search carries, aligned with `roles`.
    role_skills: list[list[str]] = Field(default_factory=list, max_length=4)
    # The city, then the country.
    locations: list[str] = Field(default_factory=list, max_length=2)
    remote: bool = False
    onsite: bool = False
    relocation: bool = False
    # Region names a relocation search asks for ("Canada", "Europe").
    relocation_places: list[str] = Field(default_factory=list, max_length=8)
    max_candidates: int = Field(default=10, ge=1, le=15)
    exclude_domains: list[str] = Field(default_factory=list, max_length=200)


class SourcingOpportunityRequest(BaseModel):
    """POST /v1/opportunities/search: the same minimized fields as discovery,
    nothing about the person beyond them."""

    roles: list[str] = Field(min_length=1, max_length=4)
    keywords: list[str] = Field(default_factory=list, max_length=6)
    locations: list[str] = Field(default_factory=list, max_length=2)
    remote: bool = False
    onsite: bool = False
    relocation: bool = False
    relocation_places: list[str] = Field(default_factory=list, max_length=8)
    include_early: bool = False
    limit: int = Field(default=30, ge=1, le=100)


class SourcingOpportunityEvidence(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # open_role, hiring_post or funding; tier open_role, likely_hiring or early_signal.
    evidence_type: str
    tier: str
    source: str
    title: str
    url: str | None = None
    excerpt: str | None = None
    locations: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    workplace_type: str | None = None
    event_at: datetime | None = None
    observed_at: datetime


class SourcingOpportunity(BaseModel):
    model_config = ConfigDict(extra="ignore")

    domain: str
    company_name: str | None = None
    tier: str
    score: float
    countries: list[str] = Field(default_factory=list)
    evidence: list[SourcingOpportunityEvidence] = Field(default_factory=list)


class SourcingOpportunities(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[SourcingOpportunity] = Field(default_factory=list)


class SourcingDiscoveryEvidence(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str
    title: str | None = None
    snippet: str | None = None


class SourcingDiscoveredPosting(BaseModel):
    """Public facts sourcing read from the company's own ATS board."""

    model_config = ConfigDict(extra="ignore")

    title: str
    url: str
    locations: list[str] = Field(default_factory=list)
    country: str | None = None
    workplace_type: str | None = None
    employment_type: str | None = None
    posted_at: datetime | None = None
    visa_sponsorship: str = "not_stated"
    relocation_support: str = "not_stated"
    # Technologies the posting names; filled for researched postings.
    skills: list[str] = Field(default_factory=list)
    # Posting text (trimmed by sourcing) and the first location's city.
    description: str | None = None
    city: str | None = None


class SourcingJobIndexResult(BaseModel):
    """One posting from sourcing's job index, found by a chip's filters."""

    model_config = ConfigDict(extra="ignore")

    domain: str
    title: str
    url: str
    provider: str | None = None
    posting_date: date | None = None
    city: str | None = None
    country: str | None = None
    workplace_type: str | None = None
    description_snippet: str | None = None


class SourcingFundingSource(BaseModel):
    model_config = ConfigDict(extra="ignore")

    provider: str
    url: str
    title: str


class SourcingFundingRound(BaseModel):
    """One round in sourcing's funding index, with the company's open roles
    (postings in discovery's shape)."""

    model_config = ConfigDict(extra="ignore")

    domain: str
    company_name: str | None = None
    stage: str | None = None
    amount_usd: int | None = None
    announced_on: date
    date_basis: str
    sources: list[SourcingFundingSource] = Field(default_factory=list)
    open_roles: list[SourcingDiscoveredPosting] = Field(default_factory=list)
    backed_by: list[str] = Field(default_factory=list)


class SourcingBacker(BaseModel):
    """An investor that lists the company on its own portfolio page."""

    model_config = ConfigDict(extra="ignore")

    name: str
    portfolio_url: str


class SourcingCompanyBackers(BaseModel):
    model_config = ConfigDict(extra="ignore")

    domain: str
    backers: list[SourcingBacker] = Field(default_factory=list)


class SourcingCompanyBackersList(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[SourcingCompanyBackers] = Field(default_factory=list)


class SourcingFundingRounds(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[SourcingFundingRound] = Field(default_factory=list)
    next_cursor: str | None = None


class SourcingCompanyEvidence(BaseModel):
    """What the company says beyond one posting (its other postings, its
    Hacker News hiring posts, its careers page), and whether it is on the UK
    register of licensed sponsors. Sent for relocation requests only."""

    model_config = ConfigDict(extra="ignore")

    visa_sponsorship: str = "not_stated"
    relocation_support: str = "not_stated"
    url: str | None = None
    uk_licensed_sponsor: bool | None = None


class SourcingDiscoveredCompany(BaseModel):
    model_config = ConfigDict(extra="ignore")

    domain: str
    company_name: str | None = None
    source: str
    resolution: str
    confidence: str
    ats_provider: str | None = None
    proof_url: str | None = None
    # ats_proof or domain_check; origin is index, ats_search or register.
    verified_via: str | None = None
    origin: str | None = None
    role_titles: list[str] = Field(default_factory=list)
    posting: SourcingDiscoveredPosting | None = None
    alternatives: list[SourcingDiscoveredPosting] = Field(default_factory=list)
    company_evidence: SourcingCompanyEvidence | None = None
    evidence: list[SourcingDiscoveryEvidence] = Field(default_factory=list)


class SourcingDiscoveryRun(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    request_id: str
    status: SourcingRunStatus
    created_at: datetime | None = None
    started_at: datetime | None = None
    error: SourcingRunError | None = None
    candidates: list[SourcingDiscoveredCompany] = Field(default_factory=list)
    rejected: dict[str, int] = Field(default_factory=dict)
    usage: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)
    timings: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class SourcingCompanyProfile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    domain: str
    name: str | None = None
    description: str | None = None
    site_url: str
    read_at: datetime
