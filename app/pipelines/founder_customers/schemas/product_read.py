"""Read my site: what is sent to inroad-sourcing's product read, what it
answers, and what this service returns to the web app. Every suggested value
names the page and the words it came from; an empty quote means it is
Introlee's own judgement."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from app.schemas.sourcing import TERMINAL_STATUSES, SourcingRunError, SourcingRunStatus


class Sourced(BaseModel):
    model_config = ConfigDict(extra="ignore")

    value: str
    quote: str = ""
    url: str = ""


class SuggestedSegment(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    why: str
    quote: str = ""
    url: str = ""


class ReadPage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str
    title: str | None = None
    page_type: str


class ProductSuggestion(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: Sourced | None = None
    one_liner: Sourced | None = None
    description: Sourced | None = None
    category: Sourced | None = None
    kind: Literal["software", "physical", "service"] | None = None
    price: Sourced | None = None
    features: list[Sourced] = Field(default_factory=list)
    works_with: list[Sourced] = Field(default_factory=list)
    who_pays: list[Sourced] = Field(default_factory=list)
    strongest_claim: Sourced | None = None
    customers_named: list[Sourced] = Field(default_factory=list)
    segments: list[SuggestedSegment] = Field(default_factory=list)


class SourcingProductReadRequest(BaseModel):
    """A public website only: no user id, name or contact details."""

    request_id: str = Field(min_length=1, max_length=255)
    website: str = Field(min_length=4, max_length=500)


class SourcingProductRead(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    request_id: str
    website: str
    status: SourcingRunStatus
    error: SourcingRunError | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    product: ProductSuggestion | None = None
    pages: list[ReadPage] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    usage: dict[str, int] | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class ProductFileRead(BaseModel):
    """What a file about the product says. Nothing of the file is kept."""

    product: ProductSuggestion
    # True when the file was longer than what is read.
    cut: bool = False


class ProductReadStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    website: HttpUrl


class ProductReadAsk(ProductReadStart):
    # Fill the product from the site and start its first search when the read
    # is done. Ignored for a product that is filled in or was searched before.
    then_search: bool = False


class ProductReadResult(BaseModel):
    """Stored once per run, then shown on the Your product page."""

    product: ProductSuggestion | None = None
    pages: list[ReadPage] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ProductReadRun(ProductReadResult):
    run_id: UUID
    status: str
    website: str
    then_search: bool = False
    error: str | None = None
    error_code: str | None = None
    created_at: datetime
    finished_at: datetime | None = None
