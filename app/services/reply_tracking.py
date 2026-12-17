"""Notices replies to outreach the user sent from their Gmail, from message
headers only, and marks the person as replied: that ends the follow-ups
agents would otherwise offer, and shows the company as responded."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import outreach as outreach_db
from app.schemas.company import CompanyStage
from app.schemas.people import PersonStage
from app.services import companies as companies_service
from app.services import people_records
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


async def check_replies(db: AsyncSession, *, user_id: UUID) -> int:
    """How many people were newly marked as replied. Nothing changes when the
    mailbox can't be read (no Gmail, or connected before reply tracking)."""
    now = datetime.now(UTC)
    threads = [
        t
        for t in await outreach_db.list_open_threads(db, user_id=user_id, since=now - WATCH_FOR)
        if t[0].sent_at is not None and due(t[0].sent_at, now)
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
        replied = await gmail_api.thread_replied(
            token, thread_id=draft.gmail_thread_id, own_address=own
        )
        if not replied:
            continue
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
        marked.add(person.id)
    await db.commit()
    return len(marked)


async def users_to_check(db: AsyncSession) -> list[UUID]:
    return await outreach_db.users_with_open_threads(db, since=datetime.now(UTC) - WATCH_FOR)
