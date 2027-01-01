"""What the Explore pages read (GET /api/explore/...). Built from our own
copy of the published industries; every count says where it comes from, and
a count sourcing could not check is null ("not known yet"), never 0."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.pipelines.industry_explore.schemas.sourcing import (
    IndustryPreview,
    IndustryProgress,
    PublishedCommunity,
    PublishedCourse,
    PublishedLatestFunding,
    PublishedPerson,
    PublishedPrimerSection,
    PublishedPrimerSource,
    PublishedSourceRef,
    PublishedSubIndustryCounts,
)


class IndustryCard(BaseModel):
    slug: str
    name: str
    blurb: str
    companies: int
    funding_rounds_12m: int | None
    hiring_posts_90d: int | None
    read_on: date
    version: int


class IndustryList(BaseModel):
    industries: list[IndustryCard]
    # Every industry we have; the page is `industries`, from `offset`.
    total: int
    limit: int
    offset: int
    has_more: bool


class CompanyCard(BaseModel):
    domain: str
    name: str
    sub_industry: str | None
    problem: str | None
    problem_slug: str | None
    approach: str | None
    one_line: str | None
    quote: str
    quote_url: str | None
    sources: list[PublishedSourceRef]
    role_words: list[str]
    software_roles_90d: int
    funding_rounds_12m: int
    hiring_posts_90d: int
    founded_year: int | None = None
    team_size: int | None = None
    country: str | None = None
    charge: str | None = None
    charge_url: str | None = None
    latest_funding: PublishedLatestFunding | None = None


class ProblemCard(BaseModel):
    slug: str
    title: str
    summary: str
    kind: Literal["shared", "other", "unknown"]
    company_count: int


class CountPoint(BaseModel):
    version: int
    read_on: date
    published_at: datetime
    companies: int
    funding_rounds_12m: int | None
    hiring_posts_90d: int | None
    known_year: int
    started_recent: int


class IndustryChangesOut(BaseModel):
    industry_slug: str
    name: str
    current: CountPoint
    # The version before `current`; null the first time we hold an industry.
    previous: CountPoint | None
    # Newest version first, up to the last two years of refreshes.
    history: list[CountPoint]


class IndustryOut(BaseModel):
    slug: str
    name: str
    blurb: str
    summary: str | None
    sub_industries: list[PublishedSubIndustryCounts]
    companies_total: int
    funding_rounds_12m: int | None
    hiring_posts_90d: int | None
    sources_note: str
    read_on: date
    problems: list[ProblemCard]
    problems_shown_first: int
    # One page of the companies, from `companies_offset`; pass
    # companies_offset + companies_limit for the next while companies_has_more.
    companies: list[CompanyCard]
    companies_limit: int
    companies_offset: int
    companies_has_more: bool
    primer_ready: bool
    missing: list[str]
    notes: list[str]
    version: int
    published_at: datetime


class ApproachOut(BaseModel):
    slug: str
    name: str
    software_roles_90d: int
    companies: list[CompanyCard]


class SoftwareRoleOut(BaseModel):
    title: str
    company_name: str
    domain: str
    url: str
    seen_on: date


class ProblemOut(BaseModel):
    industry_slug: str
    industry_name: str
    slug: str
    title: str
    summary: str
    kind: Literal["shared", "other", "unknown"]
    # False once the newest version no longer has it: the link still opens.
    active: bool
    software_fit: str | None
    software_roles_90d: int
    software_roles: list[SoftwareRoleOut]
    approaches: list[ApproachOut]
    # Companies placed in the problem without a named approach.
    other_companies: list[CompanyCard]


class PeopleOut(BaseModel):
    industry_slug: str
    people: list[PublishedPerson]
    communities: list[PublishedCommunity]


MoveKind = Literal["funding", "hiring", "launch", "other"]


class MoveOut(BaseModel):
    key: str
    kind: MoveKind
    title: str
    domain: str
    company_name: str
    happened_on: date
    proof: str
    source_url: str | None
    source_name: str


class MovingOut(BaseModel):
    industry_slug: str
    # The window shown: [since, before). The page opens on the last 30 days.
    since: date
    before: date | None
    items: list[MoveOut]
    # Pass as `before` for older days; null when there is nothing older.
    older_before: date | None


class PrimerOut(BaseModel):
    industry_slug: str
    industry_name: str
    status: Literal["ready", "not_ready"]
    audience: str
    written_on: date | None
    sections: list[PublishedPrimerSection]
    sources: list[PublishedPrimerSource]
    courses: list[PublishedCourse]


class ExploreAskIn(BaseModel):
    question: str = Field(min_length=2, max_length=300)


class ExploreAskOut(BaseModel):
    status: Literal["found", "not_covered"]
    # The page to open, for example /explore/climate-tech/grid-storage.
    href: str | None = None
    industry: str | None = None
    problem: str | None = None
    filter: Literal["hiring", "funding", "launches"] | None = None
    # When nothing fits: the industries we do cover.
    covered: list[str] = Field(default_factory=list)


class FeedItem(MoveOut):
    industry_slug: str
    industry_name: str
    # Why it is in your feed, e.g. "You follow Greg Morehead"; null in the newest list.
    because: str | None = None


class FeedOut(BaseModel):
    # How many people, companies, problems and industries the user follows or saved.
    following: int
    # News about them, newest first.
    items: list[FeedItem]
    # The newest news across every industry, for someone who follows nothing yet.
    newest: list[FeedItem]


class IndustryAskIn(BaseModel):
    words: str = Field(min_length=1, max_length=200)
    # A country or region to look in; empty or "Anywhere" means anywhere.
    location: str | None = Field(default=None, max_length=60)


class ReadSentenceIn(BaseModel):
    sentence: str = Field(min_length=1, max_length=400)


class SentenceParts(BaseModel):
    """What the model returns for one opening sentence; null where the sentence
    does not say. Model output is untrusted: extra keys are ignored, and every
    field is cleaned and capped in the service before it is returned."""

    model_config = ConfigDict(extra="ignore")

    industry: str | None = None
    question: str | None = None
    you_are: str | None = None
    where: str | None = None
    growing: str | None = None


class ReadSentenceOut(BaseModel):
    """The opening sentence read into editable parts, each our guess."""

    industry: str | None
    question: str | None
    you_are: str | None
    where: str | None
    growing: str | None


class ExploreSearch(BaseModel):
    """One industry the person searched for, newest first."""

    id: UUID
    words: str
    location: str | None
    slug: str
    name: str
    ready: bool
    searched_at: datetime


class ExploreSearchList(BaseModel):
    searches: list[ExploreSearch]


class RelatedIndustry(BaseModel):
    slug: str
    name: str
    blurb: str
    # Why it is suggested, e.g. "8 companies in both".
    why: str


class RelatedList(BaseModel):
    industries: list[RelatedIndustry]


IndustryState = Literal[
    "ready",
    "building",
    "collecting",
    "failed",
    "not_an_industry",
    "user_limit",
    "daily_limit",
    "unavailable",
]


class IndustryAskOut(BaseModel):
    """ready: open it now. building: being read and sorted, ask the state
    again. collecting: built, too few companies yet. The rest: nothing to
    open, with the reason."""

    state: IndustryState
    slug: str | None = None
    name: str | None = None
    companies: int | None = None
    progress: IndustryProgress | None = None
    # Only while building: the first of what it has found, to show as it comes.
    preview: IndustryPreview | None = None
