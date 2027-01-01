"""What a pipeline is doing now and what it finished last, and how much of the
hourly and daily limits a person has used."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

WorkKind = Literal[
    "job_search",
    "company_research",
    "contact_search",
    "draft",
    "customer_search",
    "product_read",
    "people_search",
]
WorkStatus = Literal["running", "completed", "failed"]


class WorkItem(BaseModel):
    # A run's id, or "research:<domain>".
    id: str
    kind: WorkKind
    status: WorkStatus
    # The company, person, product or website it is about.
    about: str | None = None
    company_id: UUID | None = None
    person_id: UUID | None = None
    # How many jobs, people or customers it found, when it counts them.
    found: int | None = None
    # A customer search for one thing. None: it looked for everything, or is no search.
    task: Literal["competitors", "investors", "check"] | None = None
    error: str | None = None
    started_at: datetime
    finished_at: datetime | None = None


class WorkOut(BaseModel):
    running: list[WorkItem]
    # The last five, newest first.
    finished: list[WorkItem]


class WorkFound(BaseModel):
    """One person, company or customer a run found."""

    name: str
    # Set while it is still saved, so it can be opened.
    person_id: UUID | None = None
    company_id: UUID | None = None


class WorkHistoryItem(WorkItem):
    # Who or what the search was asked for, in the person's own words.
    looked_for: str | None = None
    # The first few it found, best first. `found` has the full count.
    first_found: list[WorkFound] = Field(default_factory=list)


class WorkDay(BaseModel):
    day: date
    completed: int = 0
    failed: int = 0
    # Jobs, people or customers the goal's main search found that day.
    found: int = 0


class WorkKindTotal(BaseModel):
    kind: WorkKind
    runs: int
    found: int


class WorkStats(BaseModel):
    """The whole period, whatever is searched or filtered in the list."""

    completed: int
    failed: int
    # Half of the finished searches took less than this. None when none finished.
    typical_seconds: int | None
    # Every day of the period, oldest first, in the caller's own time.
    days: list[WorkDay]
    # Most runs first.
    kinds: list[WorkKindTotal]


class WorkHistoryOut(BaseModel):
    items: list[WorkHistoryItem]
    # How many match the search and filters, over all pages.
    total: int
    stats: WorkStats


class UsageItem(BaseModel):
    key: Literal[
        "job_searches",
        "company_research",
        "drafts",
        "ask",
        "customer_searches",
        "people_searches",
    ]
    used: int
    limit: int
    period: Literal["hour", "day"]
    # Seconds until the count starts again; 0 when nothing was used.
    resets_in: int


class UsageOut(BaseModel):
    items: list[UsageItem]
