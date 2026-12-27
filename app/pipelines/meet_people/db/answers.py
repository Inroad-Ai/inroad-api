"""What people answered and the reply being written. Every query filters by
user_id: that filter is the authorization boundary."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.meet_people.models.meet_people import MeetAnswer


async def get_answer(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> MeetAnswer | None:
    return await db.scalar(
        select(MeetAnswer)
        .where(MeetAnswer.user_id == user_id, MeetAnswer.person_id == person_id)
        .execution_options(populate_existing=True)
    )


async def answers_by_person(
    db: AsyncSession, *, user_id: UUID, person_ids: list[UUID]
) -> dict[UUID, MeetAnswer]:
    if not person_ids:
        return {}
    rows = await db.scalars(
        select(MeetAnswer)
        .where(MeetAnswer.user_id == user_id, MeetAnswer.person_id.in_(person_ids))
        .execution_options(populate_existing=True)
    )
    return {a.person_id: a for a in rows}


async def upsert_answer(
    db: AsyncSession, *, user_id: UUID, person_id: UUID, values: dict[str, Any]
) -> None:
    """`values` holds their_text, and whatever else changes. Does not commit."""
    await db.execute(
        insert(MeetAnswer)
        .values(user_id=user_id, person_id=person_id, **values)
        .on_conflict_do_update(
            index_elements=[MeetAnswer.person_id],
            set_={**values, "updated_at": func.now()},
            where=MeetAnswer.user_id == user_id,
        )
    )


async def delete_answer(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> None:
    """Does not commit."""
    await db.execute(
        delete(MeetAnswer).where(MeetAnswer.user_id == user_id, MeetAnswer.person_id == person_id)
    )
