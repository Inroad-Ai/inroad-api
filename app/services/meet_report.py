"""Meet people report: counts per week, what drives answers, how long people
take to answer, who was left out, and what to do next. Reads only `people`
and when their first message went out; keeps queries bounded by `user_id`
and `goal_id`, and never leaves the 90-day window the dashboard shows."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any, get_args
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import settings as settings_db
from app.models.person import Person
from app.pipelines.meet_people.db import meetings as meetings_db
from app.schemas.meet_report import (
    MeetReport,
    ReportAction,
    ReportLeftOut,
    ReportReason,
    ReportResponseTime,
    ReportTotals,
    ReportWeek,
    Weekday,
)

WINDOW_DAYS = 90
MAX_RESPONSE_TIMES = 8
MAX_LEFT_OUT = 6
# Fewer messages than this say nothing about a day or a reason.
MIN_SENT = 3
MIN_ANSWERED = 2
MIN_LEFT_OUT = 5
WEEKDAYS: tuple[Weekday, ...] = get_args(Weekday)

REASON_LABELS: dict[str, str] = {
    "same_problem": "Same problem",
    "same_place": "Same city",
    "same_school": "Same school",
    "same_work": "Same work",
    "you_can_help": "You can help them",
}

HEADLINES: dict[str, str] = {
    "same_problem": "you work on the same problem",
    "same_place": "you live in the same city",
    "same_school": "you went to the same school",
    "same_work": "you do the same work",
    "you_can_help": "you can help them",
}

# When each person was first written to. Nobody else is in it.
Wrote = dict[UUID, datetime]

LEFT_OUT_LABELS: dict[str, str] = {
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


def _reasons_working(people: list[Person], wrote: Wrote) -> list[ReportReason]:
    """For every common-ground kind: how often it was sent, how often that answered."""
    sent: Counter[str] = Counter()
    answered: Counter[str] = Counter()
    for person in people:
        if person.id not in wrote:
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


def _response_times(people: list[Person], wrote: Wrote) -> list[ReportResponseTime]:
    """Hours or days between first contact and the reply, per answered person."""
    rows: list[ReportResponseTime] = []
    for person in people:
        if person.id not in wrote or person.replied_at is None:
            continue
        gap = person.replied_at - wrote[person.id]
        days = max(0, gap.days)
        rows.append(ReportResponseTime(person_name=person.name, days=days))
    rows.sort(key=lambda r: r.days)
    return rows[:MAX_RESPONSE_TIMES]


def _turned_down(person: Person) -> bool:
    """What the People page lists under Not relevant."""
    return person.outcome == "wrong_person"


def _left_out(people: list[Person]) -> list[ReportLeftOut]:
    """Why people are out of the pipeline: a per-reason count, biggest first. Each
    person counts once, as they are now, whatever they were marked as before."""
    counts: Counter[str] = Counter()
    for person in people:
        if _turned_down(person) or person.stage == "closed":
            counts["dismissed"] += 1
        elif person.outcome:
            counts[person.outcome] += 1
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


def _best_reason(reasons: list[ReportReason]) -> ReportReason | None:
    """The reason that got a higher share of answers than every other one, among
    those tried often enough to compare. None on a tie or with nothing to compare."""
    enough = sorted(
        (r for r in reasons if r.sent >= MIN_SENT), key=lambda r: r.answered / r.sent, reverse=True
    )
    if len(enough) < 2:
        return None
    best, second = enough[:2]
    return best if best.answered / best.sent > second.answered / second.sent else None


def _best_day(people: list[Person], wrote: Wrote, zone: tzinfo) -> tuple[int, str] | None:
    """The weekday that got a higher share of answers than the other days, and
    the counts that show it. None when there is too little to compare."""
    sent: Counter[int] = Counter()
    answered: Counter[int] = Counter()
    for person in people:
        if person.id not in wrote:
            continue
        day = wrote[person.id].astimezone(zone).weekday()
        sent[day] += 1
        answered[day] += person.replied_at is not None
    enough = [d for d in sent if sent[d] >= MIN_SENT and answered[d] >= MIN_ANSWERED]
    if not enough:
        return None
    best = max(enough, key=lambda d: (answered[d] / sent[d], sent[d], -d))
    other_sent = sent.total() - sent[best]
    other_answered = answered.total() - answered[best]
    if other_sent < MIN_SENT or answered[best] / sent[best] <= other_answered / other_sent:
        return None
    return best, (
        f"{answered[best]} of {sent[best]} people you wrote to on a "
        f"{WEEKDAYS[best].capitalize()} answered. On other days it was "
        f"{other_answered} of {other_sent}."
    )


def _headline(sent: int, answered: int, reasons: list[ReportReason]) -> str:
    """One sub-line under the big fraction, in product voice."""
    if sent == 0:
        return "Nobody has been written to yet."
    if answered == 0:
        return "Nobody has answered yet. Keep writing; the first answers take time."
    top = _best_reason(reasons)
    if top is None or top.kind not in HEADLINES:
        return "People answered. We did not see one shared reason drive it."
    return f"People answer most when {HEADLINES[top.kind]}."


def _actions(
    people: list[Person], wrote: Wrote, reasons: list[ReportReason], zone: tzinfo
) -> list[ReportAction]:
    """Product-voice cards under the charts. Only ones the data supports."""
    out: list[ReportAction] = []
    top = _best_reason(reasons)
    if top and top.kind == "you_can_help":
        out.append(
            ReportAction(
                kind="offer_help",
                title="Offer help first",
                detail=f"{top.answered} of {top.sent} people you can help answered.",
                button_text="Show who I can help",
            )
        )
    best_day = _best_day(people, wrote, zone)
    if best_day:
        day = WEEKDAYS[best_day[0]]
        out.append(
            ReportAction(
                kind="send_day",
                title=f"Write on a {day.capitalize()}",
                detail=best_day[1],
                button_text=f"Send on {day.capitalize()}s",
                day=day,
            )
        )
    turned_down = sum(_turned_down(p) for p in people)
    if turned_down >= MIN_LEFT_OUT:
        out.append(
            ReportAction(
                kind="review_dismissed",
                title="Revisit who you left out",
                detail=(
                    f"You left out {turned_down} people recently. A quick second "
                    "look can find a good one."
                ),
                button_text="See left out",
            )
        )
    return out


async def _wrote(db: AsyncSession, *, user_id: UUID, people: list[Person]) -> Wrote:
    """When each person was first written to: sent from here, or marked by hand."""
    sent = await meetings_db.first_sends(db, user_id=user_id, person_ids=[p.id for p in people])
    times = {p.id: [t for t in (sent.get(p.id), p.contacted_at) if t] for p in people}
    return {person_id: min(known) for person_id, known in times.items() if known}


async def _zone(db: AsyncSession, user_id: UUID) -> tzinfo:
    """The user's own time zone, so a late send counts on the day it was for them."""
    row = await settings_db.get_settings_by_user_id(db, user_id=user_id)
    if row is None:
        return UTC
    try:
        return ZoneInfo(row.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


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
    wrote = await _wrote(db, user_id=user_id, people=people)

    sent_dates = [when.date() for when in wrote.values()]
    answered_dates = [p.replied_at.date() for p in people if p.replied_at is not None]
    reasons = _reasons_working(people, wrote)
    left_out = _left_out(people)

    totals = ReportTotals(
        sent=len(sent_dates),
        answered=len(answered_dates),
        sub=_headline(len(sent_dates), len(answered_dates), reasons),
    )
    return MeetReport(
        totals=totals,
        weekly=_weekly_buckets(sent_dates, answered_dates),
        reasons_working=reasons,
        response_times=_response_times(people, wrote),
        left_out=left_out,
        actions=_actions(people, wrote, reasons, await _zone(db, user_id)),
    )
