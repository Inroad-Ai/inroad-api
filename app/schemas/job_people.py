"""Finding someone to write to about one saved job, and what else the person can
do when nobody is listed anywhere."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field


class WayInKind(StrEnum):
    careers = "careers"
    linkedin = "linkedin"
    email = "email"


class WayIn(BaseModel):
    kind: WayInKind
    label: str
    # A web address, or the plain email address for `email`.
    value: str


class PeopleSearchStage(StrEnum):
    company = "company"
    team_page = "team_page"
    web = "web"


class JobPeopleRun(BaseModel):
    run_id: UUID
    status: str
    # Where it is now; null once finished.
    stage: PeopleSearchStage | None = None
    # People this search added who could answer about the job.
    found: int = 0
    ways: list[WayIn] = Field(default_factory=list)
    error: str | None = None
