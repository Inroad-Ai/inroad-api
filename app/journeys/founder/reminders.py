"""A founder's reminders, and the notifications made from what already happened:
answers, finished searches, booked calls and reminders that are due."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.journeys.founder import service
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_deals as deals_db
from app.pipelines.founder_customers.db import founder_emails as emails_db
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.db import founder_reminders as reminders_db
from app.pipelines.founder_customers.db import founder_results as results_db
from app.pipelines.founder_customers.db import founder_scheduled_replies as scheduled_db
from app.pipelines.founder_customers.db import founder_search_settings as settings_db
from app.pipelines.founder_customers.schemas.reminders import (
    FounderNotice,
    FounderNotices,
    FounderNoticeSettingsIn,
    FounderReminderChange,
    FounderReminderIn,
    FounderReminderOut,
    NoticeGroup,
)
from app.pipelines.founder_customers.services import founder_runs, outreach_contacts, search_ask
from app.services import email as email_service

MAX_OPEN = 300
DONE_DAYS = 14
# Older news is left out of the notifications.
NEWS_DAYS = 60
MAX_NOTICES = 50
MAX_UPCOMING = 10
_SEARCHES_PER_PRODUCT = 5

_GROUP: dict[str, NoticeGroup] = {
    "reply": "answers",
    "search": "companies",
    "call": "everything",
    "reminder": "everything",
    "send": "everything",
}

_NOT_FOUND = AppError(
    "founder_reminder_not_found", "We couldn't find that reminder.", status_code=404
)
_NO_PERSON = AppError(
    "founder_contact_not_found", "We couldn't find that customer.", status_code=404
)
_TOO_MANY = AppError(
    "founder_reminder_limit",
    "You have too many open reminders. Mark some done first.",
    status_code=409,
)


async def list_reminders(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> list[FounderReminderOut]:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    rows = await reminders_db.list_reminders(
        db,
        user_id=user_id,
        goal_id=goal_id,
        done_since=datetime.now(UTC) - timedelta(days=DONE_DAYS),
    )
    return [FounderReminderOut.model_validate(row) for row in rows]


async def add_reminder(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: FounderReminderIn
) -> FounderReminderOut:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    if await reminders_db.count_open(db, user_id=user_id, goal_id=goal_id) >= MAX_OPEN:
        raise _TOO_MANY
    values = body.model_dump()
    if body.person_id is not None:
        rows = await contacts_db.list_rows(
            db, user_id=user_id, goal_id=goal_id, person_id=body.person_id
        )
        if not rows:
            raise _NO_PERSON
        contact = rows[0][0]
        values["customer_key"] = contact.customer_key
        values["company"] = contact.customer.get("name")
    row = await reminders_db.add(db, values={**values, "user_id": user_id, "goal_id": goal_id})
    return FounderReminderOut.model_validate(row)


async def change_reminder(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    reminder_id: UUID,
    body: FounderReminderChange,
) -> FounderReminderOut:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    values = {key: value for key, value in body.model_dump().items() if value is not None}
    done = values.pop("done", None)
    if done is not None:
        values["done_at"] = datetime.now(UTC) if done else None
    if not values:
        raise AppError("nothing_to_change", "Nothing to change.", status_code=422)
    row = await reminders_db.change(
        db, user_id=user_id, goal_id=goal_id, reminder_id=reminder_id, values=values
    )
    if row is None:
        raise _NOT_FOUND
    return FounderReminderOut.model_validate(row)


async def remove_reminder(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, reminder_id: UUID
) -> None:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    if not await reminders_db.remove(db, user_id=user_id, goal_id=goal_id, reminder_id=reminder_id):
        raise _NOT_FOUND


def _names(found: int, names: list[str]) -> str:
    shown = ", ".join(names[:3])
    more = found - len(names[:3])
    return f"{shown} and {more} more" if more > 0 else shown


def _search_words(run: PipelineRun, result: dict[str, Any]) -> tuple[str, str]:
    """What a finished search found, by what it was for, and the page that lists it."""
    ask = search_ask.stored(run.params)
    if ask.task in ("competitors", "investors"):
        one = ask.task.removesuffix("s")
        count = len(result.get(ask.task) or [])
        found = f"{count} {one if count == 1 else ask.task} found" if count else f"no new {one}"
        return f"Search finished: {found}", f"/companies/{ask.task}"
    # Read by hand: rows saved long ago lack fields the model asks for.
    count = sum(c.get("checked") is not False for c in result.get("customers") or [])
    words = "company" if count == 1 else "companies"
    if ask.task == "check":
        return f"{len(ask.check)} checked: {count} {words} joined your list", "/companies"
    if not count:
        return "Search finished: no company fits yet", "/companies"
    return f"Search finished: {count} {words} found", "/companies"


async def _search_notices(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, since: datetime
) -> list[FounderNotice]:
    products = await products_db.list_products(db, user_id=user_id, goal_id=goal_id)
    runs = []
    product_names = {
        p.id: ((p.intent or {}).get("product") or {}).get("name") or "your product"
        for p in products
    }
    # A watched product's new companies are told once, not also as a finished search.
    alerts = [
        a
        for a in await settings_db.list_alerts(
            db, user_id=user_id, goal_id=goal_id, limit=MAX_NOTICES
        )
        if a.created_at >= since
    ]
    told = {a.run_id for a in alerts}
    for product in products:
        name = product_names[product.id]
        finished = await pipeline_run_db.list_finished_runs(
            db,
            user_id=user_id,
            kind=founder_runs.KIND,
            subject=str(product.id),
            until=datetime.now(UTC),
            limit=_SEARCHES_PER_PRODUCT,
        )
        runs += [(run, name) for run in finished if run.finished_at >= since and run.id not in told]
    results = await results_db.get_founder_results(
        db, user_id=user_id, pipeline_run_ids=[run.id for run, _ in runs]
    )
    notices = [
        FounderNotice(
            key=f"search-{a.run_id}",
            kind="search",
            at=a.created_at,
            title="New companies found" if a.found > 1 else "New company found",
            detail=(
                f"For {product_names.get(a.product_id, 'your product')}: {_names(a.found, a.names)}"
            ),
            href="/companies",
        )
        for a in alerts
    ]
    for run, name in runs:
        if run.id not in results:
            continue
        title, href = _search_words(run, results[run.id])
        notices.append(
            FounderNotice(
                key=f"search-{run.id}",
                kind="search",
                at=run.finished_at,
                title=title,
                detail=f"For {name}",
                href=href,
            )
        )
    return notices


async def _all_notices(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, now: datetime
) -> tuple[list[FounderNotice], list[FounderNotice]]:
    """What happened, and what is still to come."""
    since = now - timedelta(days=NEWS_DAYS)
    past = await _search_notices(db, user_id=user_id, goal_id=goal_id, since=since)
    upcoming: list[FounderNotice] = []

    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id)
    people = {person.id: (contact, person) for contact, person, _ in rows}
    for contact, person in people.values():
        if person.replied_at and person.replied_at >= since:
            past.append(
                FounderNotice(
                    key=f"reply-{person.id}",
                    kind="reply",
                    at=person.replied_at,
                    title=f"{person.name} answered",
                    detail=contact.customer.get("name") or "",
                    href=f"/messages/{person.id}/reply",
                )
            )

    for person_id, meeting, deal in await deals_db.calls(db, user_id=user_id, goal_id=goal_id):
        if meeting is None or person_id not in people:
            continue
        contact, person = people[person_id]
        company = contact.customer.get("name") or ""
        href = f"/companies/{person_id}/prep"
        if meeting.created_at >= since:
            past.append(
                FounderNotice(
                    key=f"call-{meeting.id}",
                    kind="call",
                    at=meeting.created_at,
                    title=f"Call booked with {person.name}",
                    detail=company,
                    href=href,
                )
            )
        if meeting.status == "planned" and deal is None and meeting.starts_at > now:
            upcoming.append(
                FounderNotice(
                    key=f"next-call-{meeting.id}",
                    kind="call",
                    at=meeting.starts_at,
                    title=f"Your call with {person.name}",
                    detail=company,
                    href=href,
                )
            )

    for reminder in await reminders_db.list_reminders(
        db, user_id=user_id, goal_id=goal_id, done_since=now
    ):
        due = reminder.due_at <= now
        notice = FounderNotice(
            # A changed date is a new reminder to the founder.
            key=f"reminder-{reminder.id}-{int(reminder.due_at.timestamp())}",
            kind="reminder",
            at=reminder.due_at,
            title=f"Reminder: {reminder.note}",
            detail=reminder.company or "",
            href="/tasks",
        )
        (past if due else upcoming).append(notice)

    for contact in await outreach_contacts.list_contacts(db, user_id=user_id, goal_id=goal_id):
        if contact.status == "scheduled" and contact.scheduled_for and contact.scheduled_for > now:
            upcoming.append(
                FounderNotice(
                    key=f"send-{contact.person_id}",
                    kind="send",
                    at=contact.scheduled_for,
                    title=f"{contact.name} gets your email",
                    detail=contact.customer.name,
                    href=f"/messages/new?person={contact.person_id}",
                )
            )
    for reply in await scheduled_db.list_for_goal(db, user_id=user_id, goal_id=goal_id):
        if reply.person_id not in people:
            continue
        contact, person = people[reply.person_id]
        waiting = reply.scheduled_for is not None
        notice = FounderNotice(
            key=f"later-{reply.id}",
            kind="send",
            at=reply.scheduled_for or reply.updated_at,
            title=(
                f"{person.name} gets your answer"
                if waiting
                else f"Your answer to {person.name} was not sent"
            ),
            detail=contact.customer.get("name") or "" if waiting else reply.send_error or "",
            href=f"/messages/{person.id}/reply",
        )
        (upcoming if waiting else past).append(notice)
    return past, upcoming


async def notices(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderNotices:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    now = datetime.now(UTC)
    state = await reminders_db.notice_state(db, user_id=user_id, goal_id=goal_id)
    muted = list(state.muted) if state else []
    read_at = state.read_at if state else None
    past, upcoming = await _all_notices(db, user_id=user_id, goal_id=goal_id, now=now)

    past = [n for n in past if _GROUP[n.kind] not in muted]
    past.sort(key=lambda n: n.at, reverse=True)
    for notice in past:
        notice.unread = read_at is None or notice.at > read_at
    upcoming.sort(key=lambda n: n.at)
    items = past[:MAX_NOTICES]
    return FounderNotices(
        items=items,
        upcoming=upcoming[:MAX_UPCOMING],
        unread_count=sum(n.unread for n in items),
        muted=muted,
        email_available=settings.founder_email_enabled and email_service.is_configured(),
        weekends=bool(state and state.weekends),
        weekly_report=bool(state and state.weekly_report),
        emails_last_week=await emails_db.count_since(
            db, user_id=user_id, goal_id=goal_id, since=now - timedelta(days=7)
        ),
    )


async def mark_read(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderNotices:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    await reminders_db.save_notice_state(
        db, user_id=user_id, goal_id=goal_id, values={"read_at": datetime.now(UTC)}
    )
    return await notices(db, user_id=user_id, goal_id=goal_id)


async def change_settings(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: FounderNoticeSettingsIn
) -> FounderNotices:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    values = body.model_dump(exclude_none=True)
    if body.muted is not None:
        values["muted"] = sorted(set(body.muted))
    if values:
        await reminders_db.save_notice_state(db, user_id=user_id, goal_id=goal_id, values=values)
    return await notices(db, user_id=user_id, goal_id=goal_id)
