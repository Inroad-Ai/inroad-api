from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

Frequency = Literal["off", "daily", "weekly"]

EMAIL_IN_TEXT = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _no_email(value: str) -> str:
    # Sourcing refuses a brief with an email address in it.
    if EMAIL_IN_TEXT.search(value):
        raise ValueError("give a company name or website, not an email address")
    return value


class LikeCompanyIn(BaseModel):
    """A company the founder would love to have: its name or website."""

    model_config = ConfigDict(extra="forbid")

    company: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=2, max_length=200),
        AfterValidator(_no_email),
    ]


class FindMoreIn(BaseModel):
    """competitors: ones not in the list yet. investors: who else funds the
    competitors in the list. check: read and decide about the companies an
    earlier search found and nobody checked."""

    model_config = ConfigDict(extra="forbid")

    task: Literal["competitors", "investors", "check"]


class SearchSettingsIn(BaseModel):
    """Only the fields sent are changed."""

    model_config = ConfigDict(extra="forbid")

    frequency: Frequency | None = None
    watching: bool | None = None
    # The hour in the founder's own time, and the days, Monday being 0.
    hour: int | None = Field(default=None, ge=0, le=23)
    days: list[Annotated[int, Field(ge=0, le=6)]] | None = Field(
        default=None, min_length=1, max_length=7
    )
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    # The most companies a day the repeat searches may add. Sent as null: no limit.
    daily_limit: int | None = Field(default=None, ge=1, le=100)
    pause_when_idle: bool | None = None
    monday_twice: bool | None = None


class SearchSettingsOut(BaseModel):
    frequency: Frequency = "off"
    next_run_at: datetime | None = None
    watching: bool = False
    hour: int | None = None
    days: list[int] = []
    timezone: str | None = None
    daily_limit: int | None = None
    # Pause after a week without signing in; when off, after two.
    pause_when_idle: bool = True
    # A second look on Mondays, for a daily search.
    monday_twice: bool = False


class FounderAlertOut(BaseModel):
    id: UUID
    product_id: UUID
    product_name: str
    run_id: UUID
    found: int
    names: list[str]
    created_at: datetime


class FounderAlertList(BaseModel):
    items: list[FounderAlertOut]
