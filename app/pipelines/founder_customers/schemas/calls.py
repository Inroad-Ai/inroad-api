"""What the founder's "before the call" and "new customer" pages read."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.pipelines.founder_customers.schemas.founder import Proof
from app.schemas.meeting import Meeting

DealResult = Literal["won", "not_yet", "no"]
StepKey = Literal["found", "sent", "answered", "call", "won"]


class FounderDealIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result: DealResult
    agreed: str | None = Field(default=None, max_length=300)


class FounderDealOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    result: DealResult
    agreed: str | None = None
    decided_at: datetime


class TimelineStep(BaseModel):
    key: StepKey
    at: datetime
    detail: str | None = None


class FounderCallOut(BaseModel):
    person_id: UUID
    product_id: UUID
    product_name: str
    company: str
    website: str | None = None
    why: str
    name: str
    title: str | None = None
    email: str | None = None
    named_buyer: bool
    proofs: list[Proof] = Field(default_factory=list)
    meeting: Meeting | None = None
    deal: FounderDealOut | None = None
    # Only the steps that happened, oldest first.
    timeline: list[TimelineStep] = Field(default_factory=list)
    messages_sent: int = 0
    days_to_yes: int | None = None
    # 1 for the first customer who said yes; null unless this one did.
    customer_number: int | None = None
    # Companies of the same kind the founder has not written to yet.
    similar_count: int = 0


class FounderCallSummary(BaseModel):
    person_id: UUID
    starts_at: datetime | None = None
    meeting_status: str | None = None
    result: DealResult | None = None
