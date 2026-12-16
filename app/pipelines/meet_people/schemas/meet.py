"""What this service keeps and returns for a meet people run."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.pipelines.meet_people.schemas.sourcing import SourcingPersonLinks, SourcingPersonSource


class Candidate(BaseModel):
    """A person while the run works on them: sourcing's answer, then the fit
    and the email this service adds."""

    name: str
    title: str | None = None
    org: str | None = None
    org_domain: str | None = None
    place: str | None = None
    links: SourcingPersonLinks = Field(default_factory=SourcingPersonLinks)
    sources: list[SourcingPersonSource] = Field(default_factory=list)
    found_by: list[str] = Field(default_factory=list)
    email: str | None = None
    email_status: str | None = None
    email_provider: str | None = None
    email_checked_at: datetime | None = None
    fit: int | None = None
    why: str | None = None


class MeetCounts(BaseModel):
    searched: int = 0
    pages_read: int = 0
    candidates: int = 0
    kept: int = 0
    removed: dict[str, int] = Field(default_factory=dict)
    olostep_credits: int = 0
    llm_calls: int = 0
    team_pages_empty: int = 0
    rounds: int = 1


class MeetSource(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    url: str
    quote: str
    seen_at: datetime | None = None


class MeetPerson(BaseModel):
    id: UUID
    name: str
    title: str | None = None
    org: str | None = None
    org_domain: str | None = None
    place: str | None = None
    links: dict[str, str | None] = Field(default_factory=dict)
    found_by: list[str] = Field(default_factory=list)
    fit: int | None = None
    why: str | None = None
    email: str | None = None
    email_status: str | None = None
    email_provider: str | None = None
    stage: str
    outcome: str | None = None
    sources: list[MeetSource] = Field(default_factory=list)


class MeetPeopleRun(BaseModel):
    run_id: UUID
    status: str
    # The step running now, or the last one that ran.
    step: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    counts: MeetCounts = Field(default_factory=MeetCounts)
    people: list[MeetPerson] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    needs_detail: bool = False
    widen_prompts: list[str] = Field(default_factory=list)
    error: str | None = None
    error_code: str | None = None
