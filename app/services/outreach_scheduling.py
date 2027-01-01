"""Sending a draft later. The database is the queue: a draft with a
scheduled_for time is sent by a job that looks every minute
(jobs/send_scheduled.py), so a restart or a lost Redis loses nothing. A send
is claimed before it starts and never repeated: if it never finishes, the
person is told to check their Sent folder, which is safer than a second copy.
Emails of a paused or done goal wait until it is active (goals/held_sends.py).
Whatever stops a send is written on the draft, so it can be shown."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import guards as admin_guards
from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.goals import db as goals_db
from app.models.outreach_draft import OutreachDraft
from app.outreach_auto import queue as auto_queue
from app.pipelines.founder_customers.services import writing_style
from app.schemas.outreach import OutreachChannel
from app.schemas.people import PersonStage
from app.services import outreach_gmail, people_records

_SOONEST = timedelta(minutes=2)
_LATEST = timedelta(days=30)
# Older than this and the moment the person chose has passed.
OVERDUE_AFTER = timedelta(hours=24)
# A send takes seconds; a claim this old belongs to a worker that died.
CLAIM_GIVE_UP = timedelta(minutes=10)
CAP_RETRY = timedelta(hours=1)

UNCONFIRMED = (
    "We could not confirm this was sent. Check your Gmail Sent folder before sending it again."
)
OVERDUE = "This was not sent at the time you chose. Pick a new time."
REPLIED = "They replied, so this follow-up was not sent."
BOUNCED = "The address bounced, so this was not sent."
DAILY_LIMIT = "Your daily sending limit was reached, so this moved to a later time."

_BAD_TIME = AppError(
    "schedule_time_invalid",
    "Pick a time at least 2 minutes from now and within 30 days.",
    status_code=422,
)
NOT_ACTIVE = AppError(
    "goal_not_active",
    "This pipeline is paused or done. Reopen it before you schedule an email.",
    status_code=409,
)
_NO_DRAFT = AppError(
    "outreach_draft_not_found", "Draft the outreach for this person first", status_code=409
)
_ALREADY_REPLIED = AppError(
    "person_replied", "They replied. Answer them instead of following up.", status_code=409
)


async def _replied(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, sequence_index: int
) -> bool:
    if sequence_index == 0:
        return False
    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    return person.stage == PersonStage.replied.value


async def schedule(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    send_at: datetime,
) -> OutreachDraft:
    send_at = send_at if send_at.tzinfo else send_at.replace(tzinfo=UTC)
    now = datetime.now(UTC)
    if not now + _SOONEST <= send_at <= now + _LATEST:
        raise _BAD_TIME
    goal = await goals_db.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal is not None and goal.status != "active":
        raise NOT_ACTIVE
    if await _replied(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
    ):
        raise _ALREADY_REPLIED
    if await writing_style.is_quiet_day(db, user_id=user_id, goal_id=goal_id, at=send_at):
        raise writing_style.QUIET_DAY
    # Every reason a send would be refused that is already known is given now,
    # not discovered at send time.
    await outreach_gmail.check_sendable(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        send_at=send_at,
    )
    draft = await outreach_db.update_draft(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        channel=OutreachChannel.email.value,
        sequence_index=sequence_index,
        values={"scheduled_for": send_at, "send_error": None, "send_claimed_at": None},
    )
    if draft is None:
        raise _NO_DRAFT
    return draft


async def cancel(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, sequence_index: int
) -> None:
    await outreach_db.update_draft(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        channel=OutreachChannel.email.value,
        sequence_index=sequence_index,
        values={"scheduled_for": None, "send_error": None, "send_claimed_at": None},
    )


async def users_due(db: AsyncSession) -> list[UUID]:
    now = datetime.now(UTC)
    return await outreach_db.users_with_due_sends(db, now=now, claimed_before=now - CLAIM_GIVE_UP)


async def send_due(db: AsyncSession, *, user_id: UUID, now: datetime | None = None) -> bool:
    """Sends the user's longest waiting due email, at most one: the gap between
    sends would refuse a second. True when it went out."""
    now = now or datetime.now(UTC)
    if await admin_guards.sending_held(db, user_id):
        return False
    await outreach_db.fail_stale_claims(
        db, user_id=user_id, claimed_before=now - CLAIM_GIVE_UP, reason=UNCONFIRMED
    )
    draft = await outreach_db.next_due_send(db, user_id=user_id, now=now)
    if draft is None:
        return False
    draft_id, goal_id, person_id = draft.id, draft.goal_id, draft.person_id
    sequence_index, planned = draft.sequence_index, draft.scheduled_for
    if not await outreach_db.claim_send(
        db, user_id=user_id, draft_id=draft_id, planned=planned, now=now
    ):
        return False

    async def finish(send_at: datetime | None = None, error: str | None = None) -> None:
        if send_at is not None:
            await auto_queue.move(
                db,
                user_id=user_id,
                person_id=person_id,
                sequence_index=sequence_index,
                planned=planned,
                moved_to=send_at,
            )
        await outreach_db.finish_send(
            db,
            user_id=user_id,
            draft_id=draft_id,
            claimed_at=now,
            scheduled_for=send_at,
            send_error=error,
        )

    if now - planned > OVERDUE_AFTER:
        await finish(error=OVERDUE)
        return False
    if await _replied(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
    ):
        await finish(error=REPLIED)
        return False
    if await writing_style.is_quiet_day(db, user_id=user_id, goal_id=goal_id, at=now):
        await finish(send_at=now + timedelta(days=1))
        return False
    try:
        await outreach_gmail.send_outreach_email(
            db,
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=sequence_index,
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
    await finish()
    return True
