"""Response shapes. Every per-tool result is optional: a failed tool is null
plus an entry in `errors`, never an exception."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class ApplyUrlState(str, Enum):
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
    title: Optional[str] = None
    description: Optional[str] = None
    headings: list[str] = Field(default_factory=list)
    word_count: int = 0
    # Capped excerpt of visible body text, synthesis input only - not rendered
    # directly anywhere, so there is no reason to keep the whole page.
    body_text: Optional[str] = None
    linkedin_url: Optional[str] = Field(
        default=None, description="Company LinkedIn page, if linked from the footer/nav"
    )
    logo_url: Optional[str] = Field(
        default=None,
        description="apple-touch-icon / favicon / og:image, in that preference order",
    )
    # Best-effort brand fingerprints found in the page source (script src,
    # meta generator). Client-facing tooling only - a homepage can never
    # reveal backend language or infra, so this is a signal for the
    # synthesis prompt, not a real dependency scan.
    detected_technologies: list[str] = Field(default_factory=list)


class NewsItem(BaseModel):
    title: str
    link: Optional[str] = None
    source: Optional[str] = None
    published: Optional[str] = None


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
    url: Optional[str] = None
    # The source's own posting id. None for sources that publish none, where
    # the persistence layer hashes domain and title instead.
    external_id: Optional[str] = None
    location: Optional[str] = None
    remote: Optional[bool] = None
    department: Optional[str] = None
    employment_type: Optional[str] = None
    # When the source says the role was first published. Deliberately not the
    # last-updated timestamp some platforms also return: that moves on any
    # edit, so it reports every role as days old regardless of age.
    posted_at: Optional[datetime] = None
    apply_url_state: ApplyUrlState = ApplyUrlState.unverified


class HiringResult(BaseModel):
    is_hiring: bool = False
    # The company name as the source states it, where it states one. Worth
    # more than the name guessed from the domain, and it is what a slug
    # guessed from the domain gets checked against.
    company_name: Optional[str] = None
    # None means "could not count", not 0 ("counted, none open").
    open_roles: Optional[int] = None
    source: Optional[str] = Field(
        default=None, description="greenhouse | lever | careers-page"
    )
    careers_url: Optional[str] = None
    # The company's own careers page, kept even when an ATS board is the
    # winning source. The two are different things: careers_url may be an
    # ATS board root, which is only reachable if the org actually serves a
    # hosted board, while this is a page on the company's own domain that we
    # fetched and got a 200 from. Whichever apply target is used, this is the
    # one that has been seen to exist.
    company_careers_url: Optional[str] = None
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


class LinkedInCompanyResult(BaseModel):
    url: str
    raw_text: str


class CompanyProfile(BaseModel):
    """LLM-synthesized narrative fields, over the raw scraped/mechanical
    results above. Every field optional: a company with too little scraped
    content to say something is a normal result, not a failed parse (same
    rule as ResumeParseResult)."""

    what_it_does: Optional[str] = None
    problem_solved: Optional[str] = None
    introduction: Optional[str] = None
    tech_stack: list[str] = Field(default_factory=list)
    company_size: Optional[str] = None
    funding: Optional[str] = None
    biggest_challenge: Optional[str] = None
    # The outreach hook: why this company is worth contacting right now.
    why_reach_out_now: Optional[str] = None


class CompanyDossier(BaseModel):
    domain: str
    homepage: Optional[HomepageResult] = None
    news: Optional[NewsResult] = None
    hiring: Optional[HiringResult] = None
    linkedin: Optional[LinkedInCompanyResult] = None
    profile: Optional[CompanyProfile] = None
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
