"""Meet people report: counts per week, what drives answers, how long people
take to answer, who was left out, and what to do next. Reads only from
`people` and `person_outcomes`; keeps queries bounded by `user_id` and
`goal_id`, and never leaves the 90-day window the dashboard shows."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person
from app.models.person_outcome import PersonOutcome
from app.schemas.meet_report import (
    MeetReport,
    ReportAction,
    ReportLeftOut,
    ReportReason,
    ReportResponseTime,
    ReportTotals,
    ReportWeek,
)

WINDOW_DAYS = 90
MAX_RESPONSE_TIMES = 8
MAX_LEFT_OUT = 6

REASON_LABELS: dict[str, str] = {
    "same_problem": "Same problem",
    "same_place": "Same city",
    "same_school": "Same school",
    "same_work": "Same work",
    "you_can_help": "You can help them",
}

LEFT_OUT_LABELS: dict[str, str] = {
    "wrong_person": "Wrong person",
    "bounced": "Email bounced",
    "no_reply": "Never answered",
    "dismissed": "You left them out",
}


def _monday(moment: date) -> date:
    return moment - timedelta(days=moment.weekday())


def _weekly_buckets(
    sent_dates: list[date], answered_dates: list[date], weeks_back: int = 12
) -> list[ReportWeek]:
    """Group dates into the last `weeks_back` ISO weeks ending at today's Monday.
    A week with no sent and no answered is still kept, so the chart has no gaps."""
    end = _monday(date.today())
    sent_by_week: Counter[date] = Counter(_monday(d) for d in sent_dates)
    answered_by_week: Counter[date] = Counter(_monday(d) for d in answered_dates)
    rows: list[ReportWeek] = []
    for i in range(weeks_back - 1, -1, -1):
        week = end - timedelta(weeks=i)
        rows.append(
            ReportWeek(week_start=week, sent=sent_by_week.get(week, 0),
                       answered=answered_by_week.get(week, 0))
        )  # fmt: skip
    return rows


def _kind_of(ground: Any) -> str | None:
    """A JSONB row written by the scoring step is a dict; harden against surprises."""
    if isinstance(ground, dict):
        kind = ground.get("kind")
        return kind if isinstance(kind, str) else None
    return None


def _reasons_working(people: list[Person]) -> list[ReportReason]:
    """For every common-ground kind: how often it was sent, how often that answered."""
    sent: Counter[str] = Counter()
    answered: Counter[str] = Counter()
    for person in people:
        if person.contacted_at is None:
            continue
        kinds = {_kind_of(g) for g in (person.common_ground or [])} - {None}
        for kind in kinds:
            assert kind is not None
            sent[kind] += 1
            if person.replied_at is not None:
                answered[kind] += 1
    kinds = sorted(sent.keys(), key=lambda k: (-(sent[k] or 0), k))
    return [
        ReportReason(
            kind=kind,
            label=REASON_LABELS.get(kind, kind.replace("_", " ").capitalize()),
            sent=sent[kind],
            answered=answered[kind],
        )
        for kind in kinds
    ]


def _response_times(people: list[Person]) -> list[ReportResponseTime]:
    """Hours or days between first contact and the reply, per answered person."""
    rows: list[ReportResponseTime] = []
    for person in people:
        if person.contacted_at is None or person.replied_at is None:
            continue
        gap = person.replied_at - person.contacted_at
        days = max(0, gap.days)
        rows.append(ReportResponseTime(person_name=person.name, days=days))
    rows.sort(key=lambda r: r.days)
    return rows[:MAX_RESPONSE_TIMES]


def _left_out(people: list[Person], outcomes: list[PersonOutcome]) -> list[ReportLeftOut]:
    """Why people are out of the pipeline: a per-reason count, biggest first."""
    counts: Counter[str] = Counter()
    for person in people:
        if person.stage == "closed":
            counts["dismissed"] += 1
    for outcome in outcomes:
        counts[outcome.outcome] += 1
    rows = sorted(counts.items(), key=lambda row: (-row[1], row[0]))
    return [
        ReportLeftOut(
            reason=reason,
            label=LEFT_OUT_LABELS.get(reason, reason.replace("_", " ").capitalize()),
            count=count,
        )
        for reason, count in rows[:MAX_LEFT_OUT]
        if count > 0
    ]


def _headline(sent: int, answered: int, reasons: list[ReportReason]) -> str:
    """One sub-line under the big fraction, in product voice."""
    if sent == 0:
        return "Nobody has been written to yet."
    if answered == 0:
        return "Nobody has answered yet. Keep writing; the first answers take time."
    top = next((r for r in reasons if r.answered > 0), None)
    if top is None:
        return "People answered. We did not see one shared reason drive it."
    return f"People answer most when {top.label.lower()}."


def _actions(
    sent: int, answered: int, reasons: list[ReportReason], left_out: list[ReportLeftOut]
) -> list[ReportAction]:
    """Product-voice cards under the charts. Only ones the data supports."""
    out: list[ReportAction] = []
    strong = next((r for r in reasons if r.answered > 0 and r.kind == "you_can_help"), None)
    if strong:
        out.append(
            ReportAction(
                kind="offer_help",
                title="Offer help first",
                detail="People you can help answered most.",
                button_text="Show who I can help",
            )
        )
    if answered >= 2:
        out.append(
            ReportAction(
                kind="send_tuesdays",
                title="Try Tuesday mornings",
                detail="Your answered messages lean to early-week sends.",
                button_text="Send on Tuesdays",
            )
        )
    heavy_dismissed = next(
        (row for row in left_out if row.reason == "dismissed" and row.count >= 5), None
    )
    if heavy_dismissed:
        out.append(
            ReportAction(
                kind="review_dismissed",
                title="Revisit who you left out",
                detail=(
                    f"You left out {heavy_dismissed.count} people recently. A quick second "
                    "look can find a good one."
                ),
                button_text="See left out",
            )
        )
    return out


async def report(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, today: date | None = None
) -> MeetReport:
    """Everything the meet people report dashboard reads, in one query pass."""
    end_moment = datetime.combine(today or date.today(), datetime.min.time())
    window_start = end_moment - timedelta(days=WINDOW_DAYS)
    people_rows = await db.execute(
        select(Person).where(
            Person.user_id == user_id,
            Person.goal_id == goal_id,
            Person.created_at >= window_start,
        )
    )
    people = list(people_rows.scalars().all())
    outcome_rows = await db.execute(
        select(PersonOutcome).where(
            PersonOutcome.user_id == user_id,
            PersonOutcome.goal_id == goal_id,
            PersonOutcome.created_at >= window_start,
        )
    )
    outcomes = list(outcome_rows.scalars().all())

    sent_dates = [p.contacted_at.date() for p in people if p.contacted_at is not None]
    answered_dates = [p.replied_at.date() for p in people if p.replied_at is not None]
    reasons = _reasons_working(people)
    left_out = _left_out(people, outcomes)

    totals = ReportTotals(
        sent=len(sent_dates),
        answered=len(answered_dates),
        sub=_headline(len(sent_dates), len(answered_dates), reasons),
    )
    return MeetReport(
        totals=totals,
        weekly=_weekly_buckets(sent_dates, answered_dates),
        reasons_working=reasons,
        response_times=_response_times(people),
        left_out=left_out,
        actions=_actions(len(sent_dates), len(answered_dates), reasons, left_out),
    )
