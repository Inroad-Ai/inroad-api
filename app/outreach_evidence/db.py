from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.meet_people.models.meet_people import PersonSource


async def person_sources(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> list[PersonSource]:
    result = await db.execute(
        select(PersonSource)
        .where(PersonSource.user_id == user_id, PersonSource.person_id == person_id)
        .order_by(PersonSource.created_at, PersonSource.id)
    )
    return list(result.scalars())


async def sources_by_person(
    db: AsyncSession, *, user_id: UUID, person_ids: list[UUID]
) -> dict[UUID, list[PersonSource]]:
    result = await db.execute(
        select(PersonSource)
        .where(PersonSource.user_id == user_id, PersonSource.person_id.in_(person_ids))
        .order_by(PersonSource.created_at, PersonSource.id)
    )
    grouped: dict[UUID, list[PersonSource]] = {}
    for source in result.scalars():
        grouped.setdefault(source.person_id, []).append(source)
    return grouped
