from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outreach_edit import OutreachEdit

KEEP_PER_USER = 20


async def add_edit(
    db: AsyncSession,
    *,
    user_id: UUID,
    person_id: UUID,
    sequence_index: int,
    before: str,
    after: str,
) -> None:
    db.add(
        OutreachEdit(
            user_id=user_id,
            person_id=person_id,
            sequence_index=sequence_index,
            before=before,
            after=after,
            # Not the transaction's now(): edits saved together must still order.
            created_at=datetime.now(UTC),
        )
    )
    await db.flush()
    keep = select(OutreachEdit.id).where(OutreachEdit.user_id == user_id)
    keep = keep.order_by(OutreachEdit.created_at.desc(), OutreachEdit.id).limit(KEEP_PER_USER)
    await db.execute(
        delete(OutreachEdit).where(OutreachEdit.user_id == user_id, OutreachEdit.id.not_in(keep))
    )
    await db.commit()


async def recent_edits(db: AsyncSession, *, user_id: UUID, limit: int) -> list[OutreachEdit]:
    rows = await db.scalars(
        select(OutreachEdit)
        .where(OutreachEdit.user_id == user_id)
        .order_by(OutreachEdit.created_at.desc(), OutreachEdit.id)
        .limit(limit)
    )
    return list(rows)
