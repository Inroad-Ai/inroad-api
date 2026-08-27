"""Response shapes. Every per-tool result is optional: a failed tool is null
plus an entry in `errors`, never an exception."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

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


class HiringResult(BaseModel):
    is_hiring: bool = False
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
    source: str = Field(description="team-page | linkedin-search, possibly suffixed +apollo")


class PeopleResult(BaseModel):
    people: list[Person] = Field(default_factory=list)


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


class CompanyDossier(BaseModel):
    domain: str
    homepage: HomepageResult | None = None
    news: NewsResult | None = None
    hiring: HiringResult | None = None
    linkedin: LinkedInCompanyResult | None = None
    people: PeopleResult | None = None
    profile: CompanyProfile | None = None
    errors: dict[str, str] = Field(
        default_factory=dict,
        description="tool name -> reason, present only for tools that failed",
    )
    partial: bool = Field(
        default=False, description="True when at least one tool failed or timed out"
    )
    from_cache: bool = Field(
        default=False,
        description="True when served from the TTL cache without any outbound HTTP",
    )
    elapsed_ms: int = 0
