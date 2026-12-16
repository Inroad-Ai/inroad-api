"""Response shapes. Every per-tool result is optional: a failed tool is null
plus an entry in `errors`, never an exception."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ApplyUrlState(StrEnum):
    """How far a posting's apply link has been shown to work.

    `board` is the common good case: the posting's board was sampled and
    served a real posting, so its links are taken at their word.
    `verified` is this exact url having been fetched. `fallback` means no
    per-role link can be trusted and the company careers page is the
    honest target. `unverified` is a check that could not be made, which
    is not the same as one that failed.
    """

    verified = "verified"
    board = "board"
    fallback = "fallback"
    unverified = "unverified"


class HomepageResult(BaseModel):
    url: str = Field(description="URL we requested")
    final_url: str = Field(description="URL after redirects")
    status_code: int
    title: str | None = None
    description: str | None = None
    headings: list[str] = Field(default_factory=list)
    word_count: int = 0
    # Capped excerpt of visible body text, synthesis input only - not rendered
    # directly anywhere, so there is no reason to keep the whole page.
    body_text: str | None = None
    linkedin_url: str | None = Field(
        default=None, description="Company LinkedIn page, if linked from the footer/nav"
    )
    logo_url: str | None = Field(
        default=None,
        description="apple-touch-icon / favicon / og:image, in that preference order",
    )


class NewsItem(BaseModel):
    title: str
    link: str | None = None
    source: str | None = None
    published: str | None = None


class NewsResult(BaseModel):
    query: str
    count: int = 0
    items: list[NewsItem] = Field(default_factory=list)


class PostingContact(BaseModel):
    """Someone a posting itself names: who the role reports to
    (relation "reports_to"), or who to contact about it ("hiring_contact")."""

    relation: str
    name: str | None = None
    title: str | None = None
    email: str | None = None
    excerpt: str


class RolePosting(BaseModel):
    """One open role with its own application link, when the source hands
    one back. careers-page extraction only sees titles in scraped markdown,
    so url stays None there - callers fall back to careers_url instead.

    Every field below title is optional because sources differ in what they
    publish: an ATS returns structured detail, a scraped careers page returns
    a line of text.
    """

    title: str
    url: str | None = None
    # The source's own posting id. None for sources that publish none, where
    # the persistence layer hashes domain and title instead.
    external_id: str | None = None
    location: str | None = None
    remote: bool | None = None
    department: str | None = None
    employment_type: str | None = None
    # When the source says the role was first published. Deliberately not the
    # last-updated timestamp some platforms also return: that moves on any
    # edit, so it reports every role as days old regardless of age.
    posted_at: datetime | None = None
    apply_url_state: ApplyUrlState = ApplyUrlState.unverified
    # Sourcing's job availability (listed_in_latest_complete_scan,
    # listed_in_latest_scan, not_seen_in_latest_scan); None for other sources.
    availability: str | None = None
    # ISO country code from the ATS, where it gives one.
    country: str | None = None
    workplace_type: str | None = None
    contacts: list[PostingContact] = Field(default_factory=list)
    # Technologies the posting names, canonical names from sourcing.
    skills: list[str] = Field(default_factory=list)
    # What the posting says about a visa or relocation help (offered,
    # not_offered, not_stated); match_fit reads it for relocation.
    visa_sponsorship: str = "not_stated"
    relocation_support: str = "not_stated"


class HiringResult(BaseModel):
    # None: unknown - a careers page was found but nothing said whether roles
    # are open. Never read as "not hiring".
    is_hiring: bool | None = False
    # The company name as the source states it, where it states one. Worth
    # more than the name guessed from the domain, and it is what a slug
    # guessed from the domain gets checked against.
    company_name: str | None = None
    # None means "could not count", not 0 ("counted, none open").
    open_roles: int | None = None
    source: str | None = Field(default=None, description="greenhouse | lever | careers-page")
    careers_url: str | None = None
    # The company's own careers page, kept even when an ATS board is the
    # winning source. The two are different things: careers_url may be an
    # ATS board root, which is only reachable if the org actually serves a
    # hosted board, while this is a page on the company's own domain that we
    # fetched and got a 200 from. Whichever apply target is used, this is the
    # one that has been seen to exist.
    company_careers_url: str | None = None
    sample_roles: list[str] = Field(default_factory=list)
    # Same roles as sample_roles, paired with a per-posting URL where the
    # source provides one. Separate field rather than changing sample_roles'
    # shape, since CompanyOut/the frontend already depend on it being titles.
    role_postings: list[RolePosting] = Field(default_factory=list)
    # Platforms beyond `source` that also confirmed hiring (indeed,
    # linkedin-jobs). Presence/URL only, no role titles: `source`
    # stays the one place role titles come from, since Greenhouse/Lever hand
    # them back as clean structured JSON and these don't.
    additional_sources: list[str] = Field(default_factory=list)
    # "<title>: <description excerpt>" for the postings in sample_roles that
    # published a body. Synthesis input for tech_stack - a job posting states
    # the company's own real stack, which a homepage script tag never can.
    # Not parallel-indexed to sample_roles: a posting with no body is simply
    # absent here rather than leaving a gap.
    sample_role_descriptions: list[str] = Field(default_factory=list)


class LinkedInCompanyResult(BaseModel):
    url: str
    raw_text: str


class PersonRole(StrEnum):
    founder = "founder"
    co_founder = "co_founder"
    executive = "executive"
    hr = "hr"
    recruiter = "recruiter"
    employee = "employee"
    # A meet people person, found by name on a public page: no company role.
    other = "other"


class EmailStatus(StrEnum):
    published = "published"
    verified = "verified"
    accept_all = "accept_all"
    unverified = "unverified"
    guessed = "guessed"
    bounced = "bounced"
    unknown = "unknown"


class Person(BaseModel):
    """One named person found at the company. `email`/`linkedin_url` are
    only ever what a source actually published next to their name - never
    guessed or constructed - except a deliberate, tagged exception: Apollo
    enrichment (services/apollo_enrichment.py) fills email for people the
    linkedin-search tier found none for, from a third-party lookup rather
    than the page itself, marked by the "+apollo" source suffix."""

    name: str
    role_category: PersonRole
    title: str | None = None
    linkedin_url: str | None = None
    email: str | None = None
    source: str = Field(
        description="company-site | job-posting | team-page | linkedin-search, possibly suffixed "
        "+apollo or +hunter"
    )
    # How far `email` can be trusted, and where it came from. Null on people
    # stored before these were recorded.
    email_status: EmailStatus | None = None
    email_confidence: int | None = Field(default=None, ge=0, le=100)
    email_provider: str | None = None
    email_checked_at: datetime | None = None
    # The page that lists the person, and when the source last saw them there.
    source_url: str | None = None
    last_seen_at: datetime | None = None


class PeopleResult(BaseModel):
    people: list[Person] = Field(default_factory=list)


class PeopleState(StrEnum):
    found = "found"
    none_listed = "none_listed"
    no_page = "no_page"
    not_collected = "not_collected"
    suppressed = "suppressed"
    failed = "failed"


class PeopleStatus(BaseModel):
    """Why a company shows the people it shows, or none: nobody listed on the
    pages read is not the same as no page to read, or collection being off."""

    state: PeopleState
    reason: str


class CompanyProfile(BaseModel):
    """LLM-synthesized narrative fields, over the raw scraped/mechanical
    results above. Every field optional: a company with too little scraped
    content to say something is a normal result, not a failed parse (same
    rule as ResumeParseResult)."""

    what_it_does: str | None = None
    problem_solved: str | None = None
    introduction: str | None = None
    tech_stack: list[str] = Field(default_factory=list)
    company_size: str | None = None
    funding: str | None = None
    biggest_challenge: str | None = None
    # The outreach hook: why this company is worth contacting right now.
    why_reach_out_now: str | None = None


class SourcedEvidence(BaseModel):
    """A verbatim excerpt of a fetched page that supports a fact."""

    source_url: str
    excerpt: str


class SourcedFact(BaseModel):
    fact_type: str
    value: dict[str, Any]
    provider: str
    model: str
    evidence: list[SourcedEvidence] = Field(default_factory=list)


class SourceDocumentRef(BaseModel):
    url: str
    page_type: str
    title: str | None = None
    # Which provider fetched it: "crawler" or "olostep".
    acquired_via: str = "crawler"


class CompanySignal(BaseModel):
    """A dated company event - from the company's own news, press or blog
    pages, or a hiring post the company made on Hacker News - with the
    excerpt that states it."""

    signal_type: str
    title: str
    description: str | None = None
    url: str
    publisher_host: str | None = None
    date: str | None = None
    # event_date when the source dates the event, else the publication date.
    date_kind: str | None = None
    # "day" or "month": a month-precise date is the first of the month.
    date_precision: str | None = None
    # first_party (the company's own pages) or hn_hiring.
    provider: str | None = None
    claim_source: str | None = None
    # Whether sourcing counts it as current today; None when not reported.
    is_current: bool | None = None
    excerpt: str | None = None


class SourcedPerson(BaseModel):
    """A person as listed on the company's own site, and where."""

    name: str
    title: str | None = None
    kind: str | None = None
    page_url: str | None = None
    excerpt: str | None = None


class SourcedProduct(BaseModel):
    """A product the company's own pages name, with the excerpt."""

    name: str
    description: str | None = None
    category: str | None = None
    url: str | None = None
    source_url: str | None = None
    excerpt: str | None = None


class SourcedLeader(BaseModel):
    """A leader named on the company's own site. Public role data only:
    contact details never come from shared research."""

    name: str
    title: str | None = None
    source_url: str | None = None
    excerpt: str | None = None


class ResearchCoverage(BaseModel):
    """What research did for one category - never a claim about the
    company. not_found means the pages read said nothing, not "none exist"."""

    # not_researched | not_found | found_verified | found_uncertain |
    # collection_failed
    status: str
    reason: str
    items: int = 0
    fresh_until: datetime | None = None


class ProviderUsage(BaseModel):
    provider: str
    operation: str
    requests: int
    retries: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_hits: int | None = None


class CompanyDossier(BaseModel):
    domain: str
    # "legacy" (services/research.py) or "sourcing" (inroad-sourcing). Facts
    # and sources are only ever filled by the sourcing backend.
    research_backend: str = "legacy"
    sourcing_run_id: str | None = None
    facts: list[SourcedFact] = Field(default_factory=list)
    sources: list[SourceDocumentRef] = Field(default_factory=list)
    signals: list[CompanySignal] = Field(default_factory=list)
    sourced_people: list[SourcedPerson] = Field(default_factory=list)
    # Wall time of each sourcing stage, milliseconds.
    stage_ms: dict[str, int] = Field(default_factory=dict)
    # Sourcing backend only (all optional, so stored legacy dossiers parse).
    products: list[SourcedProduct] = Field(default_factory=list)
    leadership: list[SourcedLeader] = Field(default_factory=list)
    coverage: dict[str, ResearchCoverage] = Field(default_factory=dict)
    researched_at: datetime | None = None
    # True when shared research finished earlier was reused (still fresh).
    research_reused: bool = False
    provider_usage: list[ProviderUsage] = Field(default_factory=list)
    # Stage-level problems that left the research partial; generic text.
    partial_failures: list[str] = Field(default_factory=list)
    homepage: HomepageResult | None = None
    news: NewsResult | None = None
    hiring: HiringResult | None = None
    linkedin: LinkedInCompanyResult | None = None
    people: PeopleResult | None = None
    people_status: PeopleStatus | None = None
    profile: CompanyProfile | None = None
    errors: dict[str, str] = Field(
        default_factory=dict,
        description="tool name -> reason, present only for tools that failed",
    )
    not_collected: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "source -> reason, for data this research did not gather or found no statement"
            " of: unknown, not a failure and not a negative finding"
        ),
    )
    partial: bool = Field(
        default=False, description="True when at least one tool failed or timed out"
    )
    from_cache: bool = Field(
        default=False,
        description="True when served from the TTL cache without any outbound HTTP",
    )
    elapsed_ms: int = 0
