from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outreach_draft import OutreachDraft
from app.models.outreach_send_log import OutreachSendLog
from app.models.person import Person


async def add_log(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    action: str,
    reason: str,
    send_at: datetime | None = None,
) -> None:
    db.add(
        OutreachSendLog(
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=sequence_index,
            action=action,
            reason=reason,
            send_at=send_at,
        )
    )
    await db.commit()


async def list_log(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, limit: int, offset: int
) -> tuple[list[OutreachSendLog], int]:
    where = (OutreachSendLog.user_id == user_id, OutreachSendLog.goal_id == goal_id)
    total = await db.scalar(select(func.count()).select_from(OutreachSendLog).where(*where))
    rows = await db.scalars(
        select(OutreachSendLog)
        .where(*where)
        .order_by(OutreachSendLog.created_at.desc(), OutreachSendLog.id)
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total or 0


async def people_named(
    db: AsyncSession, *, user_id: UUID, person_ids: list[UUID]
) -> dict[UUID, tuple[str, str | None]]:
    rows = await db.execute(
        select(Person.id, Person.name, Person.email).where(
            Person.user_id == user_id, Person.id.in_(person_ids)
        )
    )
    return {person_id: (name, email) for person_id, name, email in rows.all()}


async def sent_email_count(db: AsyncSession, *, user_id: UUID) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(OutreachDraft)
            .where(
                OutreachDraft.user_id == user_id,
                OutreachDraft.channel == "email",
                OutreachDraft.sent_at.is_not(None),
            )
        )
        or 0
    )


async def auto_sent_count(db: AsyncSession, *, user_id: UUID) -> int:
    """Emails that went out because automatic sending scheduled them."""
    return (
        await db.scalar(
            select(func.count(func.distinct(OutreachDraft.id)))
            .select_from(OutreachSendLog)
            .join(
                OutreachDraft,
                and_(
                    OutreachDraft.person_id == OutreachSendLog.person_id,
                    OutreachDraft.sequence_index == OutreachSendLog.sequence_index,
                    OutreachDraft.user_id == OutreachSendLog.user_id,
                    OutreachDraft.channel == "email",
                    OutreachDraft.sent_at.is_not(None),
                ),
            )
            .where(OutreachSendLog.user_id == user_id, OutreachSendLog.action == "scheduled")
        )
        or 0
    )


async def last_scheduled_for(db: AsyncSession, *, user_id: UUID) -> datetime | None:
    """The latest time any of the user's unsent emails is waiting for."""
    return await db.scalar(
        select(func.max(OutreachDraft.scheduled_for)).where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.channel == "email",
            OutreachDraft.sent_at.is_(None),
            OutreachDraft.scheduled_for.is_not(None),
        )
    )
