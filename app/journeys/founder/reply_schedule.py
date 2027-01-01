"""Sending the founder's answer later. The database is the queue, as for
outreach emails (services/outreach_scheduling.py), and the send itself is the
same one Send now uses (reply_send.py). A reply is not sent when either side
wrote in the meantime."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import guards as admin_guards
from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.db import send_guard as guard_db
from app.journeys.founder import reply_send, service
from app.journeys.founder.reply_schemas import (
    FounderReplyScheduleIn,
    FounderReplySendIn,
    FounderScheduledReplyOut,
)
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_scheduled_replies as scheduled_db
from app.pipelines.founder_customers.models.founder_scheduled_reply import FounderScheduledReply
from app.pipelines.founder_customers.services import writing_style
from app.services import people_records, send_guard
from app.services.connectors import connections as connections_service
from app.services.connectors import gmail_api
from app.services.outreach_scheduling import (
    BOUNCED,
    CAP_RETRY,
    CLAIM_GIVE_UP,
    DAILY_LIMIT,
    NOT_ACTIVE,
    OVERDUE,
    OVERDUE_AFTER,
    UNCONFIRMED,
)

_SOONEST = timedelta(minutes=2)
_LATEST = timedelta(days=30)

WROTE_AGAIN = "They wrote again, so your answer was not sent. Read their message first."
YOU_WROTE = "You wrote to them in the meantime, so this answer was not sent."
UNCHECKED = (
    "We could not check Gmail for a new message from them, so this was not sent. "
    "Reconnect Gmail, or send it now."
)
NO_GMAIL = "Your Gmail is not connected, so this was not sent."
FOLLOW_UP_STOPPED = "You scheduled an answer, so this follow-up was not sent."

_BAD_TIME = AppError(
    "schedule_time_invalid",
    "Pick a time at least 2 minutes from now and within 30 days.",
    status_code=422,
)
_CANNOT_CHECK = AppError(
    "reply_check_unavailable",
    "We cannot check Gmail for new messages from them, so sending later is not safe. "
    "Reconnect Gmail, or send it now.",
    status_code=409,
)
_NOTHING_WAITING = AppError(
    "scheduled_reply_gone",
    "There is nothing to cancel. It may have just been sent.",
    status_code=409,
)


def _out(row: FounderScheduledReply, *, watched: bool) -> FounderScheduledReplyOut:
    return FounderScheduledReplyOut(
        text=row.body, send_at=row.scheduled_for, error=row.send_error, watched=watched
    )


async def get_scheduled(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> FounderScheduledReplyOut | None:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    row = await scheduled_db.get(db, user_id=user_id, person_id=person_id)
    if row is None or row.goal_id != goal_id:
        return None
    _, _, thread_id = await reply_send.email_thread(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    return _out(row, watched=thread_id is not None)


async def schedule(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    body: FounderReplyScheduleIn,
) -> FounderScheduledReplyOut:
    goal = await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.status != "active":
        raise NOT_ACTIVE
    now = datetime.now(UTC)
    send_at = body.send_at
    if not now + _SOONEST <= send_at <= now + _LATEST:
        raise _BAD_TIME
    if not await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id, person_id=person_id):
        raise reply_send._NOT_FOUND
    if await writing_style.is_quiet_day(db, user_id=user_id, goal_id=goal_id, at=send_at):
        raise writing_style.QUIET_DAY

    # Before any lock: refreshing the token commits.
    token = await connections_service.get_valid_oauth_access_token(
        db, user_id=user_id, provider="gmail"
    )
    if token is None:
        raise reply_send._GMAIL_NOT_CONNECTED
    _, _, thread_id = await reply_send.email_thread(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    if thread_id is not None:
        own = await gmail_api.mailbox_address(token)
        activity = own and await gmail_api.thread_activity(
            token, thread_id=thread_id, own_address=own, recipient=None, since=now
        )
        if not activity:
            raise _CANNOT_CHECK

    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id, for_update=True
    )
    people_records.ensure_outreach_open(person)
    if not person.email:
        raise reply_send._NO_RECIPIENT
    text = body.text.strip()
    await guard_db.lock_user_sends(db, user_id=user_id)
    if await reply_send.already_sent(db, user_id=user_id, person_id=person_id, text=text):
        raise reply_send._ALREADY_SENT
    # Every reason already known to refuse the send is given now.
    send_guard.check_message(
        email_status=person.email_status,
        body=text,
        sequence_index=0,
        allow_risky=body.allow_risky,
    )
    await send_guard.check_recipient(
        db, user_id=user_id, goal_id=goal_id, email=person.email, now=send_at
    )
    await scheduled_db.remove(db, user_id=user_id, person_id=person_id)
    row = FounderScheduledReply(
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        body=text,
        allow_risky=body.allow_risky,
        scheduled_for=send_at,
        created_at=datetime.now(UTC),
    )
    db.add(row)
    # A follow-up still waiting would cross this answer.
    await outreach_db.stop_waiting_sends(
        db, user_id=user_id, person_id=person_id, reason=FOLLOW_UP_STOPPED
    )
    await db.commit()
    await db.refresh(row)
    return _out(row, watched=thread_id is not None)


async def cancel(db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID) -> None:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    # Waits for a send in progress, so "cancelled" is never said of a sent reply.
    await guard_db.lock_user_sends(db, user_id=user_id)
    row = await scheduled_db.get(db, user_id=user_id, person_id=person_id)
    if row is None or row.goal_id != goal_id:
        raise _NOTHING_WAITING
    await scheduled_db.remove(db, user_id=user_id, person_id=person_id)
    await db.commit()


async def users_due(db: AsyncSession) -> list[UUID]:
    now = datetime.now(UTC)
    return await scheduled_db.users_due(db, now=now, claimed_before=now - CLAIM_GIVE_UP)


async def _written_since(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, since: datetime
) -> str | None:
    """Why the reply must not go now, or None. Raises when Gmail is not there."""
    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    if person.replied_at and person.replied_at > since:
        return WROTE_AGAIN
    emails, _, thread_id = await reply_send.email_thread(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    if any(d.sent_at and d.sent_at > since for d in emails):
        return YOU_WROTE
    if thread_id is None:
        return None
    recipient = person.email
    token = await connections_service.get_valid_oauth_access_token(
        db, user_id=user_id, provider="gmail"
    )
    if token is None:
        return NO_GMAIL
    own = await gmail_api.mailbox_address(token)
    activity = own and await gmail_api.thread_activity(
        token, thread_id=thread_id, own_address=own, recipient=recipient, since=since
    )
    if not activity:
        return UNCHECKED
    if activity.replied:
        return WROTE_AGAIN
    if activity.bounced:
        return BOUNCED
    return YOU_WROTE if activity.answered else None


async def send_due(db: AsyncSession, *, user_id: UUID, now: datetime | None = None) -> bool:
    """Sends the user's longest waiting due reply, at most one. True when it went."""
    now = now or datetime.now(UTC)
    if await admin_guards.sending_held(db, user_id):
        return False
    await scheduled_db.fail_stale_claims(
        db, user_id=user_id, claimed_before=now - CLAIM_GIVE_UP, reason=UNCONFIRMED
    )
    row = await scheduled_db.next_due(db, user_id=user_id, now=now)
    if row is None:
        return False
    row_id, goal_id, person_id = row.id, row.goal_id, row.person_id
    planned, since = row.scheduled_for, row.created_at
    body = FounderReplySendIn(text=row.body, allow_risky=row.allow_risky)
    if not await scheduled_db.claim(db, user_id=user_id, row_id=row_id, planned=planned, now=now):
        return False

    async def finish(send_at: datetime | None = None, error: str | None = None) -> None:
        await scheduled_db.set_state(
            db,
            user_id=user_id,
            row_id=row_id,
            values={"scheduled_for": send_at, "claimed_at": None, "send_error": error},
        )
        await db.commit()

    if now - planned > OVERDUE_AFTER:
        await finish(error=OVERDUE)
        return False
    if await writing_style.is_quiet_day(db, user_id=user_id, goal_id=goal_id, at=now):
        await finish(send_at=now + timedelta(days=1))
        return False
    try:
        stop = await _written_since(
            db, user_id=user_id, goal_id=goal_id, person_id=person_id, since=since
        )
        if stop:
            await finish(error=stop)
            return False
        await reply_send.send_reply(
            db,
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            body=body,
            scheduled_id=row_id,
        )
    except AppError as exc:
        await db.rollback()
        if exc.code == "send_too_soon":
            wait = (exc.details or {}).get("retry_after_seconds", 0)
            await finish(send_at=now + timedelta(seconds=wait))
        elif exc.code == "send_cap_reached":
            await finish(send_at=now + CAP_RETRY, error=DAILY_LIMIT)
        elif exc.code == "gmail_unreachable":
            await finish(error=UNCONFIRMED)
        elif exc.code == admin_guards.SENDING_HELD.code:
            await finish(send_at=planned)
        else:
            await finish(error=exc.message)
        return False
    return True
