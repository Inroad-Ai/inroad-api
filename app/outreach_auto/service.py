"""Automatic sending of a drafted first message, only for a user who chose
that mode. Each decision is written to the log, whichever way it goes."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import settings
from app.db import outreach as outreach_db
from app.goals import db as goals_db
from app.journeys.registry import get_journey
from app.outreach_auto import db
from app.outreach_auto.rules import refusal
from app.outreach_evidence import service as evidence_service
from app.pipelines.founder_customers.services import left_out
from app.schemas.outreach import OutreachChannel
from app.schemas.settings import SendingMode
from app.services import agent_sending, outreach_scheduling, people_records
from app.services import outreach as outreach_service
from app.services import settings as settings_service
from app.services.connectors import connections as connections_service
from app.services.connectors import gmail_api

_FIRST_SLOT_AFTER = timedelta(minutes=3)
_EXTRA_GAP_MINUTES = (3, 9)


def _next_slot(last: datetime | None, now: datetime, rng: random.Random) -> datetime:
    earliest = now + _FIRST_SLOT_AFTER
    if last is None or last < now:
        return earliest
    gap = timedelta(seconds=settings.send_min_gap_seconds + rng.randint(*_EXTRA_GAP_MINUTES) * 60)
    return max(earliest, last + gap)


async def _always_asks(session: AsyncSession, *, user_id: UUID, goal_id: UUID) -> bool:
    goal = await goals_db.get_goal(session, user_id=user_id, goal_id=goal_id)
    return goal is not None and get_journey(goal.journey).always_ask


async def consider_first_message(
    session: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    rng: random.Random | None = None,
) -> str:
    """Schedules the saved first email if the user chose automatic sending and
    the rules allow it; otherwise leaves it for them and says why. Returns
    "scheduled", "manual", "held" for a journey that always asks, or the reason it was left."""
    if await _always_asks(session, user_id=user_id, goal_id=goal_id):
        return "held"
    user_settings = await settings_service.get_settings(session, user_id=user_id)
    if user_settings.sending_mode is not SendingMode.automatic:
        return "manual"
    if await left_out.is_left_out(session, user_id=user_id, goal_id=goal_id, person_id=person_id):
        return "manual"
    person = await people_records.get_person(
        session, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    pack = await evidence_service.get_evidence_pack(
        session, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    drafts = await outreach_db.list_drafts(
        session, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    email = next(
        (d for d in drafts if d.channel == OutreachChannel.email.value and d.sequence_index == 0),
        None,
    )
    if email is None:
        return "manual"
    own_approvals = max(
        await db.sent_email_count(session, user_id=user_id)
        - await db.auto_sent_count(session, user_id=user_id),
        0,
    )
    reason = refusal(
        sequence_index=0,
        strongest=max((f.strength for f in pack.facts if f.quotable), default=None),
        email_status=person.email_status,
        warnings=await outreach_service.draft_warnings(session, user_id=user_id, draft=email),
        own_approvals=own_approvals,
    )
    if reason is not None:
        await db.add_log(
            session,
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=0,
            action="skipped",
            reason=reason,
        )
        return reason
    slot = _next_slot(
        await db.last_scheduled_for(session, user_id=user_id),
        datetime.now(UTC),
        rng or random.Random(),
    )
    try:
        scheduled = await outreach_scheduling.schedule(
            session,
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=0,
            send_at=slot,
        )
    except AppError as exc:
        await db.add_log(
            session,
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=0,
            action="skipped",
            reason=exc.code,
        )
        return exc.code
    await db.add_log(
        session,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        action="scheduled",
        reason="rules_allowed_it",
        send_at=scheduled.scheduled_for,
    )
    return "scheduled"


async def _log(
    session: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    action: str,
    reason: str,
    send_at: datetime | None = None,
) -> str:
    await db.add_log(
        session,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        action=action,
        reason=reason,
        send_at=send_at,
    )
    return reason


async def consider_follow_up(
    session: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    rng: random.Random | None = None,
) -> str:
    """Schedules a saved follow-up when the person chose automatic sending and automatic
    follow-ups, the governor says it is due and the same strict rules hold, after the Gmail
    thread was read again just now: a reply seen then, or a thread that cannot be read, sends
    nothing. Returns "scheduled", "manual", "held" for a journey that always asks, or the
    reason it was left."""
    if await _always_asks(session, user_id=user_id, goal_id=goal_id):
        return "held"
    user_settings = await settings_service.get_settings(session, user_id=user_id)
    if user_settings.sending_mode is not SendingMode.automatic or not user_settings.auto_follow_ups:
        return "manual"
    if await left_out.is_left_out(session, user_id=user_id, goal_id=goal_id, person_id=person_id):
        return "manual"
    skip = partial(
        _log,
        session,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        action="skipped",
    )
    drafts = await outreach_db.list_drafts(
        session, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    email = next(
        (
            d
            for d in drafts
            if d.channel == OutreachChannel.email.value and d.sequence_index == sequence_index
        ),
        None,
    )
    if email is None:
        return "manual"
    # The governor's own answer, asked again now rather than trusted from when it was drafted.
    if not await agent_sending.follow_up_is_due(
        session,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
    ):
        return await skip(reason="follow_up_not_due")
    person = await people_records.get_person(
        session, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    pack = await evidence_service.get_evidence_pack(
        session, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    reason = refusal(
        sequence_index=sequence_index,
        strongest=max((f.strength for f in pack.facts if f.quotable), default=None),
        email_status=person.email_status,
        warnings=await outreach_service.draft_warnings(session, user_id=user_id, draft=email),
        own_approvals=await _own_approvals(session, user_id),
        follow_ups_automatic=True,
    )
    if reason is not None:
        return await skip(reason=reason)
    previous = next((d for d in drafts if d.sequence_index == sequence_index - 1), None)
    reply = await _live_thread(session, user_id=user_id, person=person, sent=previous)
    if reply is not None:
        return await skip(reason=reply)
    slot = _next_slot(
        await db.last_scheduled_for(session, user_id=user_id),
        datetime.now(UTC),
        rng or random.Random(),
    )
    try:
        scheduled = await outreach_scheduling.schedule(
            session,
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=sequence_index,
            send_at=slot,
        )
    except AppError as exc:
        return await skip(reason=exc.code)
    await _log(
        session,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        action="scheduled",
        reason="rules_allowed_it",
        send_at=scheduled.scheduled_for,
    )
    return "scheduled"


async def _own_approvals(session: AsyncSession, user_id: UUID) -> int:
    return max(
        await db.sent_email_count(session, user_id=user_id)
        - await db.auto_sent_count(session, user_id=user_id),
        0,
    )


async def _live_thread(
    session: AsyncSession, *, user_id: UUID, person: Any, sent: Any
) -> str | None:
    """Why the thread says to stop, or None when it was read and holds no reply. A thread that
    cannot be read counts as a reason: the stored 'replied' mark can be a day old."""
    token = await connections_service.get_valid_oauth_access_token(
        session, user_id=user_id, provider="gmail"
    )
    own = await gmail_api.mailbox_address(token) if token else None
    if not token or not own or sent is None or sent.gmail_thread_id is None or sent.sent_at is None:
        return "thread_unreadable"
    activity = await gmail_api.thread_activity(
        token,
        thread_id=sent.gmail_thread_id,
        own_address=own,
        recipient=person.email,
        since=sent.sent_at - timedelta(minutes=5),
    )
    if activity is None:
        return "thread_unreadable"
    if activity.replied:
        return "replied"
    return "bounced" if activity.bounced else None
