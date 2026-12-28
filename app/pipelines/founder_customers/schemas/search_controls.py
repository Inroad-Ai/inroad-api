from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

Frequency = Literal["off", "daily", "weekly"]

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _no_email(value: str) -> str:
    # Sourcing refuses a brief with an email address in it.
    if _EMAIL.search(value):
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


class SearchSettingsIn(BaseModel):
    """Only the fields sent are changed."""

    model_config = ConfigDict(extra="forbid")

    frequency: Frequency | None = None
    watching: bool | None = None


class SearchSettingsOut(BaseModel):
    frequency: Frequency = "off"
    next_run_at: datetime | None = None
    watching: bool = False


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
