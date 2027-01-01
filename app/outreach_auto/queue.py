"""Emails waiting to go out on their own, and taking them back.

A queued email is automatic when the send log holds a "scheduled" decision for
the same draft and time. Picking another time by hand therefore makes it the
person's own, and a send the worker moves takes its log row with it."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.company import Company
from app.models.goal import Goal
from app.models.outreach_draft import OutreachDraft
from app.models.outreach_send_log import OutreachSendLog
from app.models.person import Person

STOPPED = "you_stopped_it"
# Far above what the daily send cap lets anyone queue.
_LIST_LIMIT = 500

_AUTOMATIC = exists().where(
    OutreachSendLog.user_id == OutreachDraft.user_id,
    OutreachSendLog.person_id == OutreachDraft.person_id,
    OutreachSendLog.sequence_index == OutreachDraft.sequence_index,
    OutreachSendLog.action == "scheduled",
    OutreachSendLog.send_at == OutreachDraft.scheduled_for,
)


def _queued(user_id: UUID) -> tuple:
    return (
        OutreachDraft.user_id == user_id,
        OutreachDraft.channel == "email",
        OutreachDraft.sent_at.is_(None),
        OutreachDraft.scheduled_for.is_not(None),
    )


async def list_queued(
    db: AsyncSession, *, user_id: UUID
) -> list[tuple[OutreachDraft, Person, Company | None, Goal, bool]]:
    """Every goal's, soonest first."""
    result = await db.execute(
        select(OutreachDraft, Person, Company, Goal, _AUTOMATIC.label("automatic"))
        .join(Person, and_(Person.id == OutreachDraft.person_id, Person.user_id == user_id))
        .join(Goal, and_(Goal.id == OutreachDraft.goal_id, Goal.user_id == user_id))
        .outerjoin(Company, and_(Company.id == Person.company_id, Company.user_id == user_id))
        .where(*_queued(user_id))
        .order_by(OutreachDraft.scheduled_for, OutreachDraft.created_at)
        .limit(_LIST_LIMIT)
    )
    return [(d, p, c, g, automatic) for d, p, c, g, automatic in result.all()]


async def cancel_one(db: AsyncSession, *, user_id: UUID, draft_id: UUID) -> bool:
    """False when there is nothing left to take back: it is sending or gone."""
    result = await db.execute(
        update(OutreachDraft)
        .where(
            *_queued(user_id),
            OutreachDraft.id == draft_id,
            OutreachDraft.send_claimed_at.is_(None),
        )
        .values(scheduled_for=None, send_error=None)
        .returning(OutreachDraft.id)
    )
    cancelled = result.scalar_one_or_none() is not None
    await db.commit()
    return cancelled


async def stop_automatic(db: AsyncSession, *, user_id: UUID, follow_ups_only: bool = False) -> int:
    """Takes back what automatic sending queued, and logs each one. Does not
    touch what the person scheduled, or an email already being sent."""
    where = [*_queued(user_id), OutreachDraft.send_claimed_at.is_(None), _AUTOMATIC]
    if follow_ups_only:
        where.append(OutreachDraft.sequence_index > 0)
    drafts = list(await db.scalars(select(OutreachDraft).where(*where).with_for_update()))
    for draft in drafts:
        db.add(
            OutreachSendLog(
                user_id=user_id,
                goal_id=draft.goal_id,
                person_id=draft.person_id,
                sequence_index=draft.sequence_index,
                action="skipped",
                reason=STOPPED,
            )
        )
        draft.scheduled_for = None
        draft.send_error = None
    await db.commit()
    return len(drafts)


async def move(
    db: AsyncSession,
    *,
    user_id: UUID,
    person_id: UUID,
    sequence_index: int,
    planned: datetime,
    moved_to: datetime,
) -> None:
    """Keeps an automatic send automatic when the worker pushes it back. Does
    not commit."""
    await db.execute(
        update(OutreachSendLog)
        .where(
            OutreachSendLog.user_id == user_id,
            OutreachSendLog.person_id == person_id,
            OutreachSendLog.sequence_index == sequence_index,
            OutreachSendLog.action == "scheduled",
            OutreachSendLog.send_at == planned,
        )
        .values(send_at=moved_to)
    )
