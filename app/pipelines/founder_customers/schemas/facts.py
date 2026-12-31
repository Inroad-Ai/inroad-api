"""Facts about a company or a person that a page or the founder's own account
gave. Every field may be empty: an unknown is never filled with a guess."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

SocialKind = Literal["linkedin", "x", "facebook", "instagram", "github", "youtube"]


class SocialLink(BaseModel):
    kind: SocialKind
    url: str


class CompanyFacts(BaseModel):
    """Read from the company's own home page."""

    name: str | None = None
    about: str | None = None
    logo_url: str | None = None
    industry: str | None = None
    # City, region and country, as the site writes them.
    place: str | None = None
    founded: int | None = None
    links: list[SocialLink] = Field(default_factory=list)


class Funding(BaseModel):
    """The newest funding round a report names, and the page it was read on.
    Stage and amount are the report's own words, so either may be missing."""

    stage: str | None = None
    amount_usd: int | None = None
    reported_on: date
    url: str | None = None


class SiteLook(BaseModel):
    """The first look at a founder's own site, before it is read in full."""

    status: Literal["done", "unreachable"]
    website: str
    facts: CompanyFacts | None = None
