"""Scheduled emails of a goal that is paused or done. They wait: the send jobs
skip them (goals/db.py, is_active), and nothing is deleted. When the goal is
active again, the ones whose time has passed get a new time here, because the
send jobs give up on an email that is a day late."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import settings
from app.models.outreach_draft import OutreachDraft
from app.outreach_auto import queue as auto_queue
from app.pipelines.founder_customers.models.founder_scheduled_reply import FounderScheduledReply

# Time to look at what is about to go, and to cancel it.
RELEASE_AFTER = timedelta(minutes=10)


async def release(db: AsyncSession, *, user_id: UUID, goal_id: UUID, now: datetime) -> int:
    """Gives every email that missed its time a new one, in the order they were
    planned. Times still to come stay as they are. Does not commit, so it lands
    together with the goal's new status."""
    first = now + RELEASE_AFTER
    gap = timedelta(seconds=settings.send_min_gap_seconds)
    replies = await db.scalars(
        select(FounderScheduledReply)
        .where(
            FounderScheduledReply.user_id == user_id,
            FounderScheduledReply.goal_id == goal_id,
            FounderScheduledReply.scheduled_for < first,
            FounderScheduledReply.claimed_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    drafts = await db.scalars(
        select(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.channel == "email",
            OutreachDraft.sent_at.is_(None),
            OutreachDraft.scheduled_for < first,
            OutreachDraft.send_claimed_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    late = sorted([*replies, *drafts], key=lambda row: row.scheduled_for)
    for position, row in enumerate(late):
        planned, row.scheduled_for = row.scheduled_for, first + position * gap
        row.send_error = None
        if isinstance(row, OutreachDraft):
            # Keeps an automatic send marked as automatic.
            await auto_queue.move(
                db,
                user_id=user_id,
                person_id=row.person_id,
                sequence_index=row.sequence_index,
                planned=planned,
                moved_to=row.scheduled_for,
            )
    return len(late)
