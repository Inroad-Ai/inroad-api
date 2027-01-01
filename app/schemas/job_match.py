"""Shapes shared by the job search: what a saved job says about itself, and the
one-off ways to look wider."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

Workplace = Literal["remote", "hybrid", "onsite"]


class JobFacts(BaseModel):
    """What the opening itself says, for the list and its filters. Null means the
    posting does not say, never a guess."""

    place: str | None = None
    workplace: Workplace | None = None
    # The posting's own words, such as "$120,000 - $150,000".
    salary: str | None = None
    # Such as "3 days a week in the office".
    office_days: str | None = None
    # The one thing most likely to count against the person.
    gap: str | None = None
    # In another city than the person's own: listed after the jobs they can reach.
    other_city: bool = False


class Widen(StrEnum):
    """Loosens one search only. The profile stays as it is."""

    remote = "remote"
    older = "older"


class WidenOption(BaseModel):
    key: Widen
    label: str
    # Openings the last search left out for this reason.
    count: int
