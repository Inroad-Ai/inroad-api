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
    # Why they said no. Left out keeps what is saved; empty clears it.
    reason: str | None = Field(default=None, max_length=200)


class FounderDealOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    result: DealResult
    agreed: str | None = None
    lost_reason: str | None = None
    decided_at: datetime


class TimelineStep(BaseModel):
    key: StepKey
    at: datetime
    detail: str | None = None


class LearntPoint(BaseModel):
    title: str
    detail: str | None = None


class KindResult(BaseModel):
    """How one kind of customer has answered so far, counted from saved records."""

    kind: str
    written: int
    answered: int
    said_yes: int
    # The middle number of days from the first message to their answer.
    days_to_answer: int | None = None


class FounderLearnt(BaseModel):
    """What a yes taught: the reason they were chosen, what the founder noted
    from the call, and how each kind of customer answers."""

    why_chosen: str | None = None
    mattered: list[LearntPoint] = Field(default_factory=list)
    kinds: list[KindResult] = Field(default_factory=list)
    has_notes: bool = False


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
    # Only once they said yes.
    learnt: FounderLearnt | None = None


class FounderCallSummary(BaseModel):
    person_id: UUID
    starts_at: datetime | None = None
    meeting_status: str | None = None
    result: DealResult | None = None
    lost_reason: str | None = None
