"""Reads what came back on outreach the user sent from their Gmail, from
message headers only. A reply marks the person as replied: that ends the
follow-ups agents would otherwise offer, and shows the company as responded.
A bounce marks the address bad, so it is never written to again and counts
toward the bounce pause. Either way, what was still scheduled for them is
stopped. Automatic replies are ignored."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import outreach as outreach_db
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.schemas.company import CompanyStage
from app.schemas.people import PersonOutcomeValue, PersonStage
from app.services import companies as companies_service
from app.services import outreach_scheduling, people_records, person_outcomes
from app.services.connectors import connections as connections_service
from app.services.connectors import gmail_api

logger = logging.getLogger(__name__)

# Older threads are not watched: a reply after this long is not a reply to this outreach.
WATCH_FOR = timedelta(days=45)
# Replies come soonest after sending, so fresh threads are read on every run and
# old ones rarely: the cron runs at :05 and :35, and this keeps the calls per
# person small as the number of open threads grows.
_FRESH = timedelta(days=3)
_RECENT = timedelta(days=14)


def due(sent_at: datetime, now: datetime) -> bool:
    """Whether a thread sent at `sent_at` is read on this run."""
    age = now - sent_at
    first_half_hour = now.minute < 30
    if age < _FRESH:
        return True
    if age < _RECENT:
        return first_half_hour and now.hour % 6 == 0
    return first_half_hour and now.hour == 6


_MOVED_ON = (CompanyStage.researched.value, CompanyStage.contacted.value)
# A bounce can be stamped a little before the moment the send was recorded.
_CLOCK_SLACK = timedelta(minutes=5)


async def check_replies(db: AsyncSession, *, user_id: UUID) -> int:
    """How many people were newly marked as replied or bounced. Nothing changes
    when the mailbox can't be read (no Gmail, or connected before reply
    tracking)."""
    now = datetime.now(UTC)
    threads = [
        t
        for t in await outreach_db.list_open_threads(db, user_id=user_id, since=now - WATCH_FOR)
        if t[0].sent_at is not None
        and t[1].outcome != PersonOutcomeValue.bounced.value
        and due(t[0].sent_at, now)
    ]
    if not threads:
        return 0
    token = await connections_service.get_valid_oauth_access_token(
        db, user_id=user_id, provider="gmail"
    )
    own = await gmail_api.mailbox_address(token) if token else None
    if not token or not own:
        return 0
    marked: set[UUID] = set()
    for draft, person, company in threads:
        if person.id in marked or draft.gmail_thread_id is None:
            continue
        activity = await gmail_api.thread_activity(
            token,
            thread_id=draft.gmail_thread_id,
            own_address=own,
            recipient=person.email,
            since=draft.sent_at - _CLOCK_SLACK,
        )
        if activity is None or not (activity.replied or activity.bounced):
            continue
        if activity.replied:
            await _mark_replied(db, user_id=user_id, draft=draft, person=person, company=company)
            reason = outreach_scheduling.REPLIED
        else:
            await person_outcomes.set_outcome(
                db,
                user_id=user_id,
                goal_id=draft.goal_id,
                person_id=person.id,
                outcome=PersonOutcomeValue.bounced,
            )
            reason = outreach_scheduling.BOUNCED
        await outreach_db.stop_waiting_sends(
            db, user_id=user_id, person_id=person.id, reason=reason
        )
        marked.add(person.id)
    await db.commit()
    return len(marked)


async def _mark_replied(
    db: AsyncSession,
    *,
    user_id: UUID,
    draft: OutreachDraft,
    person: Person,
    company: Company | None,
) -> None:
    await people_records.update_person_stage(
        db,
        user_id=user_id,
        goal_id=draft.goal_id,
        person_id=person.id,
        new_stage=PersonStage.replied,
    )
    if company is not None and company.stage in _MOVED_ON:
        await companies_service.update_stage(
            db,
            user_id=user_id,
            goal_id=draft.goal_id,
            company_id=company.id,
            new_stage=CompanyStage.responded,
        )


async def users_to_check(db: AsyncSession) -> list[UUID]:
    return await outreach_db.users_with_open_threads(db, since=datetime.now(UTC) - WATCH_FOR)
