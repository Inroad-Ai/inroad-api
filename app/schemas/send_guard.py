from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DoNotContactIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["email", "domain"]
    value: str = Field(min_length=3, max_length=254)
    reason: str | None = Field(default=None, max_length=500)


class DoNotContactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: Literal["email", "domain"]
    value: str
    reason: str | None
    created_at: datetime


class DomainCheckItem(BaseModel):
    status: Literal["ok", "missing", "unknown"]
    message: str


class DomainCheckOut(BaseModel):
    """Whether the connected Gmail's domain is set up for sending: spf, dmarc,
    dkim. Empty for a Gmail address, which Google manages."""

    domain: str
    managed_by_google: bool
    checks: dict[str, DomainCheckItem] = Field(default_factory=dict)
    message: str
