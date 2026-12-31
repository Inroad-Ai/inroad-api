"""The shape of a meet people report, read by the frontend to render the
dashboard. One schema per tile; the service picks only what it has, and a
tile with no data falls back to an empty list the frontend reads quietly."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class ReportTotals(BaseModel):
    """The one-line headline the dashboard opens with."""

    model_config = ConfigDict(extra="forbid")

    sent: int = Field(ge=0, description="People the user wrote to in the window.")
    answered: int = Field(ge=0, description="People who answered inside the window.")
    # Short product-voice sentence the service writes once the counts are known.
    sub: str = ""


class ReportWeek(BaseModel):
    """One bar in the sent + answered chart, from Monday to Monday."""

    model_config = ConfigDict(extra="forbid")

    week_start: date
    sent: int = Field(ge=0)
    answered: int = Field(ge=0)


class ReportReason(BaseModel):
    """One row of what drives answers: a common-ground kind, sent vs answered."""

    model_config = ConfigDict(extra="forbid")

    kind: str  # same_problem, same_place, same_school, same_work, you_can_help
    label: str  # The row's product-voice words, so the frontend has nothing to translate.
    sent: int = Field(ge=0)
    answered: int = Field(ge=0)


class ReportResponseTime(BaseModel):
    """How long one person took to answer, so the dashboard can show a slider row."""

    model_config = ConfigDict(extra="forbid")

    person_name: str
    days: int = Field(ge=0)


class ReportLeftOut(BaseModel):
    """One reason people were left out and how many it covers."""

    model_config = ConfigDict(extra="forbid")

    reason: str  # dismissed, bounced, no_reply
    label: str  # Product-voice words.
    count: int = Field(ge=0)


class ReportAction(BaseModel):
    """One of the `What to do with this` cards. The frontend owns the button."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["offer_help", "send_day", "review_dismissed"]
    title: str
    detail: str
    button_text: str
    day: Weekday | None = Field(default=None, description="Set for send_day: the day to send on.")


class MeetReport(BaseModel):
    """Everything the meet people report dashboard reads from the backend."""

    model_config = ConfigDict(extra="forbid")

    totals: ReportTotals
    weekly: list[ReportWeek] = Field(default_factory=list)
    reasons_working: list[ReportReason] = Field(default_factory=list)
    response_times: list[ReportResponseTime] = Field(default_factory=list)
    left_out: list[ReportLeftOut] = Field(default_factory=list)
    actions: list[ReportAction] = Field(default_factory=list)
