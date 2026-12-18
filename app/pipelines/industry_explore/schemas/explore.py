"""What the Explore pages read (GET /api/explore/...). Built from our own
copy of the published industries; every count says where it comes from, and
a count sourcing could not check is null ("not known yet"), never 0."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.pipelines.industry_explore.schemas.sourcing import (
    PublishedCommunity,
    PublishedCourse,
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


class ProblemCard(BaseModel):
    slug: str
    title: str
    summary: str
    kind: Literal["shared", "other", "unknown"]
    company_count: int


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
    companies: list[CompanyCard]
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
