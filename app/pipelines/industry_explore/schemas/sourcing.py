"""What inroad-sourcing publishes for one industry (GET /v1/industries and
/v1/industries/{slug}; sourcing's app/pipelines/industry_explore/schemas/
package.py). Unknown fields are ignored, so sourcing can add one first."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Read(BaseModel):
    model_config = ConfigDict(extra="ignore")


class PublishedSourceRef(_Read):
    source: str
    url: str | None = None


class PublishedLatestFunding(_Read):
    amount_usd: int | None = None
    announced_on: date
    stage: str | None = None
    is_first: bool = False


class PublishedCompany(_Read):
    domain: str
    name: str
    sub_industry: str | None = None
    problem: str | None = None
    problem_slug: str | None = None
    approach: str | None = None
    one_line: str | None = None
    quote: str
    quote_url: str | None = None
    sources: list[PublishedSourceRef] = Field(default_factory=list)
    role_words: list[str] = Field(default_factory=list)
    software_roles_90d: int = 0
    funding_rounds_12m: int = 0
    hiring_posts_90d: int = 0
    founded_year: int | None = None
    team_size: int | None = None
    country: str | None = None
    charge: str | None = None
    charge_url: str | None = None
    latest_funding: PublishedLatestFunding | None = None


class PublishedSubIndustryCounts(_Read):
    slug: str
    name: str
    companies: int
    funding_rounds_12m: int | None
    hiring_posts_90d: int | None
    known_year: int = 0
    started_recent: int = 0


class PublishedCounts(_Read):
    companies: int
    funding_rounds_12m: int | None
    hiring_posts_90d: int | None
    by_sub_industry: list[PublishedSubIndustryCounts]
    known_year: int = 0
    started_recent: int = 0
    sources_note: str
    read_on: date


class PublishedEvent(_Read):
    key: str
    kind: Literal["funding", "hiring", "launch", "other"]
    title: str
    domain: str
    company_name: str
    happened_on: date
    proof: str
    source_url: str | None = None
    source_name: str
    found_on: date


class PublishedPerson(_Read):
    key: str
    name: str
    role: str
    kind: str
    domain: str | None = None
    company_name: str | None = None
    why: str
    source_url: str | None = None
    source: str = "company_site"
    backs: list[str] = Field(default_factory=list)


class PublishedCommunity(_Read):
    name: str
    url: str
    why_join: str


class PublishedCourse(_Read):
    title: str
    url: str


class PublishedApproach(_Read):
    slug: str
    name: str
    domains: list[str]
    software_roles_90d: int = 0


class PublishedSoftwareRole(_Read):
    title: str
    company_name: str
    domain: str
    url: str
    seen_on: date


class PublishedProblem(_Read):
    slug: str
    title: str
    summary: str
    kind: Literal["shared", "other", "unknown"]
    approaches: list[PublishedApproach]
    domains: list[str]
    software_roles_90d: int = 0
    software_fit: str | None = None
    software_roles: list[PublishedSoftwareRole] = Field(default_factory=list)


class PublishedPrimerSentence(_Read):
    text: str
    sources: list[int]


class PublishedPrimerSection(_Read):
    heading: str
    sentences: list[PublishedPrimerSentence]


class PublishedPrimerSource(_Read):
    n: int
    title: str
    url: str | None = None
    on: date | None = None


class PublishedPrimer(_Read):
    status: Literal["ready", "not_ready"]
    audience: str = "software"
    written_on: date | None = None
    sections: list[PublishedPrimerSection] = Field(default_factory=list)
    sources: list[PublishedPrimerSource] = Field(default_factory=list)
    courses: list[PublishedCourse] = Field(default_factory=list)


class PublishedSubIndustry(_Read):
    slug: str
    name: str


class IndustryPackage(_Read):
    schema_version: int
    slug: str
    name: str
    blurb: str
    summary: str | None = None
    sub_industries: list[PublishedSubIndustry]
    counts: PublishedCounts
    companies: list[PublishedCompany]
    problems: list[PublishedProblem]
    problems_shown_first: int
    events: list[PublishedEvent]
    people: list[PublishedPerson]
    communities: list[PublishedCommunity] = Field(default_factory=list)
    primer: PublishedPrimer
    missing: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class PublishedTotals(_Read):
    companies: int
    funding_rounds_12m: int
    problems: int


class IndustryVersion(_Read):
    slug: str
    name: str
    version: int
    published_at: datetime
    totals: PublishedTotals


class IndustryVersionList(_Read):
    industries: list[IndustryVersion]


class IndustryDetail(IndustryVersion):
    package: IndustryPackage


class SourcingIndustryRequest(_Read):
    status: Literal[
        "existing", "created", "not_an_industry", "daily_limit", "unavailable", "not_found"
    ]
    slug: str | None = None
    name: str | None = None


class IndustryProgress(_Read):
    """What a build is doing now. step: search, then collect, sort, count,
    moving, people, problems, primer, publish; copy is this app's own."""

    step: str
    searches_done: int | None = None
    searches_total: int | None = None
    found_search: int | None = None
    found_wikidata: int | None = None
    # News searches during the seed: done of total, and the stories found.
    news_done: int | None = None
    news_total: int | None = None
    news_found: int | None = None
    candidates: int | None = None
    sites_read: int | None = None
    sites_total: int | None = None
    companies: int | None = None
    problems: int | None = None
    people: int | None = None
    news: int | None = None


class PreviewCompany(_Read):
    domain: str
    name: str
    one_line: str | None = None
    sub_industry: str | None = None
    # False while its site is read and sorted: it may still be left out.
    checked: bool = False


class PreviewPart(_Read):
    slug: str
    name: str
    companies: int


class PreviewProblem(_Read):
    slug: str
    title: str
    summary: str
    company_count: int


class IndustryPreview(_Read):
    """A few of each kind a first build has found so far. Shown while it runs
    and never stored: the published package replaces it."""

    companies: list[PreviewCompany] = Field(default_factory=list)
    parts: list[PreviewPart] = Field(default_factory=list)
    events: list[PublishedEvent] = Field(default_factory=list)
    people: list[PublishedPerson] = Field(default_factory=list)
    problems: list[PreviewProblem] = Field(default_factory=list)
    communities: list[PublishedCommunity] = Field(default_factory=list)


class SourcingIndustryStatus(_Read):
    slug: str
    name: str | None = None
    state: Literal["building", "published", "collecting", "failed", "unknown"]
    version: int | None = None
    companies: int | None = None
    progress: IndustryProgress | None = None
    preview: IndustryPreview | None = None
