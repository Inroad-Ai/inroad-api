"""Automatic sending of a drafted first message, only for a user who chose
that mode. Each decision is written to the log, whichever way it goes."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import settings
from app.db import outreach as outreach_db
from app.outreach_auto import db
from app.outreach_auto.rules import refusal
from app.outreach_evidence import service as evidence_service
from app.schemas.outreach import OutreachChannel
from app.schemas.settings import SendingMode
from app.services import outreach as outreach_service
from app.services import outreach_scheduling, people_records
from app.services import settings as settings_service

_FIRST_SLOT_AFTER = timedelta(minutes=3)
_EXTRA_GAP_MINUTES = (3, 9)


def _next_slot(last: datetime | None, now: datetime, rng: random.Random) -> datetime:
    earliest = now + _FIRST_SLOT_AFTER
    if last is None or last < now:
        return earliest
    gap = timedelta(seconds=settings.send_min_gap_seconds + rng.randint(*_EXTRA_GAP_MINUTES) * 60)
    return max(earliest, last + gap)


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
    "scheduled", "manual" or the reason it was left."""
    user_settings = await settings_service.get_settings(session, user_id=user_id)
    if user_settings.sending_mode is not SendingMode.automatic:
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
