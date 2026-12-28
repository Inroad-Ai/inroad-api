"""The founder's numbers: found, written to, answered, calls and won, in total
and per week. Every number counts saved rows. Pure: no database here."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from app.pipelines.founder_customers.schemas.reports import (
    AnswerTime,
    FounderReport,
    KindAnswers,
    LeftOutCount,
    Numbers,
    WeekNumbers,
)
from app.pipelines.founder_customers.services.history import ContactRow

WEEKS = 6
MAX_KINDS = 6
MAX_ANSWER_TIMES = 6


def _monday(moment: datetime) -> date:
    day = moment.astimezone(UTC).date()
    return day - timedelta(days=day.weekday())


def _written_at(contact: ContactRow) -> datetime | None:
    """When the founder first reached them. An answer also proves they did."""
    sent = [d.sent_at for d in contact.drafts if d.sent_at]
    if contact.contacted_at:
        sent.append(contact.contacted_at)
    return min(sent) if sent else contact.replied_at


def _emails_sent(contact: ContactRow) -> list[datetime]:
    sent = [d.sent_at for d in contact.drafts if d.sent_at]
    # Sent by hand elsewhere and marked here: one message.
    return sent or ([contact.contacted_at] if contact.contacted_at else [])


def _waiting(contact: ContactRow) -> bool:
    return (
        not contact.replied_at
        and not _written_at(contact)
        and any(d.channel == "email" for d in contact.drafts)
    )


def _answers(rows: Sequence[tuple[str, bool]]) -> list[KindAnswers]:
    """Written to and answered per label, the best share of answers first."""
    written = Counter(label for label, _ in rows)
    answered = Counter(label for label, replied in rows if replied)
    return sorted(
        (
            KindAnswers(label=label, written=total, answered=answered[label])
            for label, total in written.items()
        ),
        key=lambda k: (-k.answered / k.written, -k.answered, k.label),
    )[:MAX_KINDS]


def build(
    *,
    contacts: Sequence[ContactRow],
    found_at: Sequence[datetime | None],
    left_out: Sequence[str],
    now: datetime,
) -> FounderReport:
    """`found_at` has one entry per company found, `left_out` one reason per
    company the founder left out."""
    first = _monday(now) - timedelta(weeks=WEEKS - 1)
    weeks = {
        start: WeekNumbers(start=start)
        for start in (first + timedelta(weeks=i) for i in range(WEEKS))
    }
    totals = Numbers()

    def count(field: str, moment: datetime | None) -> None:
        setattr(totals, field, getattr(totals, field) + 1)
        week = weeks.get(_monday(moment)) if moment else None
        if week:
            setattr(week, field, getattr(week, field) + 1)

    for moment in found_at:
        count("found", moment)

    kind_rows: list[tuple[str, bool]] = []
    reason_rows: list[tuple[str, bool]] = []
    times: list[tuple[datetime, AnswerTime]] = []
    for contact in contacts:
        written = _written_at(contact)
        for moment in _emails_sent(contact):
            count("sent", moment)
        if written:
            count("written", written)
            kind_rows.append((contact.kind, bool(contact.replied_at)))
            if contact.reason:
                reason_rows.append((contact.reason, bool(contact.replied_at)))
        if contact.replied_at:
            count("answered", contact.replied_at)
            if written and written < contact.replied_at:
                days = (contact.replied_at.date() - written.date()).days
                times.append((contact.replied_at, AnswerTime(name=contact.company, days=days)))
        if contact.call:
            count("calls", contact.call.starts_at)
        if contact.deal and contact.deal.result == "won":
            count("won", contact.deal.decided_at)

    kinds = _answers(kind_rows)
    rank = {k.label: i for i, k in enumerate(kinds) if k.answered}
    waiting = sorted(
        (c for c in contacts if _waiting(c)),
        key=lambda c: (rank.get(c.kind, len(rank)), c.added_at),
    )
    return FounderReport(
        totals=totals,
        reply_rate=totals.answered / totals.written if totals.written else None,
        weeks=list(weeks.values()),
        by_kind=kinds,
        by_reason=_answers(reason_rows),
        answer_times=[
            t for _, t in sorted(times, key=lambda item: item[0], reverse=True)[:MAX_ANSWER_TIMES]
        ],
        left_out=[
            LeftOutCount(reason=reason, count=total)
            for reason, total in Counter(left_out).most_common()
        ],
        drafts_waiting=len(waiting),
        next_to_send=waiting[0].company if waiting else None,
    )
