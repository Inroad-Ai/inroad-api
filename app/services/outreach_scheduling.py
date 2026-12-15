"""Sending a draft later: the user picks a time, a deferred job sends it then
through the one send path. An edit, a redraft or a cancel clears the time, so
what goes out is always what the user scheduled."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.models.outreach_draft import OutreachDraft
from app.schemas.outreach import OutreachChannel
from app.services import outreach_gmail

logger = logging.getLogger(__name__)

JOB = "send_scheduled_job"
_SOONEST = timedelta(minutes=2)
_LATEST = timedelta(days=30)
_BAD_TIME = AppError(
    "schedule_time_invalid",
    "Pick a time at least 2 minutes from now and within 30 days.",
    status_code=422,
)
_NO_DRAFT = AppError(
    "outreach_draft_not_found", "Draft the outreach for this person first", status_code=409
)


async def _email(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, sequence_index: int
) -> OutreachDraft | None:
    drafts = await outreach_db.list_drafts(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    return next(
        (
            d
            for d in drafts
            if d.channel == OutreachChannel.email.value and d.sequence_index == sequence_index
        ),
        None,
    )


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
    # Every reason a send would be refused (closed contact, no address, no
    # Gmail, already sent) is checked now, not discovered at send time.
    await outreach_gmail.check_sendable(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, sequence_index=sequence_index
    )
    draft = await outreach_db.update_draft(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        channel=OutreachChannel.email.value,
        sequence_index=sequence_index,
        values={"scheduled_for": send_at},
    )
    if draft is None:
        raise _NO_DRAFT
    await get_arq_pool().enqueue_job(
        JOB,
        str(user_id),
        str(goal_id),
        str(person_id),
        sequence_index,
        send_at.isoformat(),
        _defer_until=send_at,
        _job_id=f"scheduled-send:{draft.id}:{send_at.isoformat()}",
    )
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
        values={"scheduled_for": None},
    )


async def send_due(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    planned: datetime,
) -> bool:
    """Sends only if this draft is still scheduled for exactly this time:
    anything else means it was edited, redrafted, rescheduled or cancelled."""
    draft = await _email(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, sequence_index=sequence_index
    )
    if draft is None or draft.sent_at is not None or draft.scheduled_for != planned:
        return False
    await outreach_db.update_draft(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        channel=OutreachChannel.email.value,
        sequence_index=sequence_index,
        values={"scheduled_for": None},
    )
    await outreach_gmail.send_outreach_email(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, sequence_index=sequence_index
    )
    return True
