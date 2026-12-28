"""What a pipeline is doing now and what it finished last, and how much of the
hourly and daily limits a person has used."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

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
    error: str | None = None
    started_at: datetime
    finished_at: datetime | None = None


class WorkOut(BaseModel):
    running: list[WorkItem]
    # The last five, newest first.
    finished: list[WorkItem]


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
