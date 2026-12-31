"""What the History page, the Reports page and the website checks send back."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.pipelines.founder_customers.schemas.facts import CompanyFacts

EventKind = Literal[
    "search",
    "search_failed",
    "site_read",
    "contact_added",
    "email_written",
    "email_sent",
    "answered",
    "call_booked",
    "call_done",
    "won",
    "not_yet",
    "said_no",
]


class HistoryStep(BaseModel):
    label: str
    detail: str


class HistoryEvent(BaseModel):
    id: str
    at: datetime
    kind: EventKind
    actor: Literal["you", "inroad"]
    # Who did it, as the page says it: "You", "Finder", "Writer".
    by: str
    title: str
    detail: str
    steps: list[HistoryStep] = Field(default_factory=list)


class FounderHistory(BaseModel):
    """Newest first."""

    events: list[HistoryEvent]


class Numbers(BaseModel):
    found: int = 0
    written: int = 0
    sent: int = 0
    answered: int = 0
    calls: int = 0
    won: int = 0


class WeekNumbers(Numbers):
    # The Monday of the week, UTC.
    start: date


class KindAnswers(BaseModel):
    label: str
    written: int
    answered: int


class AnswerTime(BaseModel):
    name: str
    days: int


class LeftOutCount(BaseModel):
    # One of the not-a-fit reasons.
    reason: str
    count: int


class FounderReport(BaseModel):
    totals: Numbers
    # Answered out of written to, 0 to 1; null before anyone was written to.
    reply_rate: float | None
    weeks: list[WeekNumbers]
    by_kind: list[KindAnswers]
    # The same, by why the company was chosen. Empty until a reason is known.
    by_reason: list[KindAnswers] = Field(default_factory=list)
    answer_times: list[AnswerTime]
    left_out: list[LeftOutCount]
    # Companies with a written email that has not gone yet.
    drafts_waiting: int
    # The one to send next: of the kind that answers best, else the oldest.
    next_to_send: str | None


class SafetyCheck(BaseModel):
    label: str
    passed: bool


class CheckedPage(BaseModel):
    url: str
    readable: bool
    # Why an AI assistant cannot read it; null when it can.
    problem: str | None = None
    title: str | None = None
    # Words in the page as it arrives, before any script runs.
    words: int | None = None
    seconds: float | None = None


class SiteFinding(BaseModel):
    """One thing checked, in the founder's words."""

    id: str
    # buy: can a buyer act on it; found: Google and AI assistants; speed; safe.
    area: Literal["buy", "found", "speed", "safe"]
    impact: Literal["high", "medium", "low"]
    label: str
    passed: bool
    seen: str
    fix: str
    # The pages it is about, when it is not the home page.
    pages: list[str] = Field(default_factory=list)


class SiteLookup(BaseModel):
    """How the home page looks to a search engine and when it is shared."""

    title: str | None = None
    description: str | None = None
    share_image: str | None = None
    built_with: str | None = None
    language: str | None = None
    words: int = 0
    weight_kb: int = 0
    facts: CompanyFacts | None = None


class SiteCheck(BaseModel):
    status: Literal["done", "no_site", "unreachable"]
    website: str | None = None
    checked_at: datetime | None = None
    # How long the home page took to arrive from our server.
    seconds: float | None = None
    safety: list[SafetyCheck] = Field(default_factory=list)
    pages: list[CheckedPage] = Field(default_factory=list)
    findings: list[SiteFinding] = Field(default_factory=list)
    lookup: SiteLookup | None = None
