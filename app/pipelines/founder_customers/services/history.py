"""The founder's history, built from rows the journey already keeps. Nothing
here is recorded separately, so it only says what those rows prove. Pure: no
database here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from app.pipelines.founder_customers.schemas.reports import HistoryEvent, HistoryStep

MAX_EVENTS = 200


@dataclass(frozen=True)
class SearchRow:
    id: str
    product: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    companies: int = 0
    competitors: int = 0
    investors: int = 0
    task: str = "all"
    # How many companies a check was asked about.
    asked: int = 0


@dataclass(frozen=True)
class SiteReadRow:
    id: str
    status: str
    started_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class DraftRow:
    id: str
    channel: str
    first: bool
    created_at: datetime
    sent_at: datetime | None


@dataclass(frozen=True)
class DealRow:
    result: str
    decided_at: datetime
    agreed: str | None = None


@dataclass(frozen=True)
class CallRow:
    booked_at: datetime
    starts_at: datetime
    done: bool
    minutes: int


@dataclass(frozen=True)
class ContactRow:
    """One customer the founder chose to write to, with what happened after."""

    person_id: str
    person: str
    company: str
    kind: str
    added_at: datetime
    contacted_at: datetime | None = None
    replied_at: datetime | None = None
    drafts: Sequence[DraftRow] = field(default_factory=tuple)
    call: CallRow | None = None
    deal: DealRow | None = None
    # Why this company, from the checks it passed; None when none of them says.
    reason: str | None = None

    @property
    def label(self) -> str:
        if not self.person or self.person == self.company:
            return self.company
        return f"{self.person} at {self.company}"


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _took(start: datetime, end: datetime) -> str:
    seconds = max(int((end - start).total_seconds()), 0)
    if seconds < 90:
        return _plural(seconds, "second", "seconds")
    return _plural(round(seconds / 60), "minute", "minutes")


def _found_by(row: SearchRow, companies: str) -> tuple[str, str]:
    """The event's title and what else it says, by what the search was for."""
    competitors = _plural(row.competitors, "competitor", "competitors")
    investors = _plural(row.investors, "investor", "investors")
    if row.task == "competitors":
        return f"Found {competitors}", ""
    if row.task == "investors":
        return f"Found {investors}", ""
    if row.task == "check":
        return f"Checked {_plural(row.asked, 'company', 'companies')}", f"Kept {row.companies}."
    return f"Found {companies}", f"Also {competitors}, {investors}."


def _search_event(row: SearchRow) -> HistoryEvent | None:
    if row.status == "failed":
        return HistoryEvent(
            id=f"search:{row.id}",
            at=row.finished_at or row.started_at,
            kind="search_failed",
            actor="inroad",
            by="Finder",
            title="A search did not finish",
            detail=f"For {row.product}",
        )
    if row.status != "completed" or row.finished_at is None:
        return None
    found = _plural(row.companies, "company", "companies")
    title, more = _found_by(row, found)
    return HistoryEvent(
        id=f"search:{row.id}",
        at=row.finished_at,
        kind="search",
        actor="inroad",
        by="Finder",
        title=title,
        detail=f"For {row.product}. {more}".strip() if more else f"For {row.product}",
        steps=[
            HistoryStep(label="Searched for", detail=row.product),
            HistoryStep(label="Took", detail=_took(row.started_at, row.finished_at)),
            HistoryStep(label="Result", detail=f"{title}. {more}".strip()),
        ],
    )


def _read_event(row: SiteReadRow) -> HistoryEvent | None:
    if row.status != "completed" or row.finished_at is None:
        return None
    return HistoryEvent(
        id=f"read:{row.id}",
        at=row.finished_at,
        kind="site_read",
        actor="inroad",
        by="Finder",
        title="Read your website",
        detail=f"It took {_took(row.started_at, row.finished_at)}",
    )


def _contact_events(contact: ContactRow, now: datetime) -> list[HistoryEvent]:
    def event(key: str, at: datetime, kind: str, by: str, title: str, detail: str) -> HistoryEvent:
        return HistoryEvent(
            id=f"{key}:{contact.person_id}",
            at=at,
            kind=kind,
            actor="you" if by == "You" else "inroad",
            by=by,
            title=title,
            detail=detail,
        )

    name = contact.label
    events = [
        event(
            "added",
            contact.added_at,
            "contact_added",
            "You",
            f"You chose to write to {name}",
            contact.kind,
        )
    ]
    for draft in contact.drafts:
        note = "email" if draft.channel == "email" else "LinkedIn note"
        what = note if draft.first else f"follow-up {note}"
        article = "an" if what == "email" else "a"
        events.append(
            event(
                f"written:{draft.id}",
                draft.created_at,
                "email_written",
                "Writer",
                f"Wrote {article} {what} to {name}",
                "Ready for you to read",
            )
        )
        if draft.sent_at:
            events.append(
                event(
                    f"sent:{draft.id}",
                    draft.sent_at,
                    "email_sent",
                    "You",
                    f"Your {what} to {name} went out",
                    "You sent it",
                )
            )
    if contact.contacted_at and not any(d.sent_at for d in contact.drafts):
        events.append(
            event(
                "marked",
                contact.contacted_at,
                "email_sent",
                "You",
                f"You wrote to {name}",
                "You marked it as sent",
            )
        )
    if contact.replied_at:
        events.append(
            event(
                "answered",
                contact.replied_at,
                "answered",
                "Introlee",
                f"{contact.person or contact.company} answered",
                contact.company,
            )
        )
    call = contact.call
    if call:
        length = f"{call.minutes} minutes"
        events.append(
            event(
                "booked",
                call.booked_at,
                "call_booked",
                "You",
                f"You booked a call with {name}",
                length,
            )
        )
        if call.done and call.starts_at <= now:
            events.append(
                event(
                    "call",
                    call.starts_at,
                    "call_done",
                    "You",
                    f"You had a call with {name}",
                    length,
                )
            )
    deal = contact.deal
    if deal:
        kind, title = {
            "won": ("won", f"{contact.company} became a customer"),
            "not_yet": ("not_yet", f"{contact.company} said not yet"),
            "no": ("said_no", f"{contact.company} said no"),
        }[deal.result]
        events.append(event("deal", deal.decided_at, kind, "You", title, deal.agreed or ""))
    return events


def build(
    *,
    searches: Sequence[SearchRow],
    reads: Sequence[SiteReadRow],
    contacts: Sequence[ContactRow],
    now: datetime,
) -> list[HistoryEvent]:
    """Newest first, the latest MAX_EVENTS."""
    events = [e for e in map(_search_event, searches) if e]
    events += [e for e in map(_read_event, reads) if e]
    for contact in contacts:
        events += _contact_events(contact, now)
    events.sort(key=lambda e: (e.at, e.id), reverse=True)
    return events[:MAX_EVENTS]
