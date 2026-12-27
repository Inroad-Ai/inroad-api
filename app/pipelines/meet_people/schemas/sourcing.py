"""What inroad-sourcing's /v1/people-searches takes and answers. The request
has no user id, no user name and no email address; sourcing refuses one."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.sourcing import TERMINAL_STATUSES, SourcingRunError, SourcingRunStatus


def web_url(value: str | None) -> str | None:
    """Only http and https links are kept: the web app shows them as links."""
    if value and value.strip().lower().startswith(("http://", "https://")):
        return value.strip()
    return None


class SourcingPlan(BaseModel):
    """Sourcing's plan. Sent back unchanged for a wider round."""

    model_config = ConfigDict(extra="ignore")

    kinds: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)
    role_synonyms: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    places: list[str] = Field(default_factory=list)
    queries: list[str] = Field(default_factory=list)
    too_vague: bool = False
    widen_prompts: list[str] = Field(default_factory=list)


class SourcingPeopleSearchRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=255)
    who: str
    why: str = ""
    where: list[str] = Field(default_factory=list)
    leave_out: list[str] = Field(default_factory=list)
    skip_names: list[str] = Field(default_factory=list, max_length=100)
    skip_domains: list[str] = Field(default_factory=list, max_length=50)
    round: int = Field(default=0, ge=0, le=2)
    plan: SourcingPlan | None = None


class SourcingPersonSource(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str
    kind: str
    quote: str
    seen_at: datetime | None = None


class SourcingPersonLinks(BaseModel):
    model_config = ConfigDict(extra="ignore")

    website: str | None = None
    linkedin: str | None = None
    github: str | None = None
    # A public contact page of the person or of the page's organization.
    contact: str | None = None

    @field_validator("contact")
    @classmethod
    def _web_only(cls, value: str | None) -> str | None:
        return web_url(value)


class SourcingOpenToTalk(BaseModel):
    """Exact words of a page that say the person is happy to be contacted."""

    model_config = ConfigDict(extra="ignore")

    quote: str
    url: str


class SourcingFoundPerson(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    title: str | None = None
    org: str | None = None
    org_domain: str | None = None
    place: str | None = None
    # Only an address the person published themselves (GitHub).
    email: str | None = None
    links: SourcingPersonLinks = Field(default_factory=SourcingPersonLinks)
    sources: list[SourcingPersonSource] = Field(default_factory=list)
    found_by: list[str] = Field(default_factory=list)
    # GitHub only: the bio and up to 3 repositories, for scoring.
    context: str | None = None
    open_to_talk: SourcingOpenToTalk | None = None


class SourcingFoundCompany(BaseModel):
    model_config = ConfigDict(extra="ignore")

    domain: str
    name: str
    source_url: str
    why: str = ""
    # Sourcing already read its team page: not read again here.
    team_page_read: bool = False


class SourcingPeopleSearch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: Any
    request_id: str
    status: SourcingRunStatus
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: SourcingRunError | None = None
    plan: SourcingPlan | None = None
    companies: list[SourcingFoundCompany] = Field(default_factory=list)
    people: list[SourcingFoundPerson] = Field(default_factory=list)
    # While it runs: who it has found so far, before its final checks.
    partial_people: list[SourcingFoundPerson] = Field(default_factory=list)
    removed: dict[str, int] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    usage: dict[str, Any] | None = None
    needs_detail: bool = False
    progress: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES
