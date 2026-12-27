"""Meetings with one person, for every journey. Every query filters by user_id:
that filter is the authorization boundary."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.meet_people.models.meet_people import Meeting


async def get_meeting(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> Meeting | None:
    return await db.scalar(
        select(Meeting).where(Meeting.user_id == user_id, Meeting.person_id == person_id)
    )


async def meetings_by_person(
    db: AsyncSession, *, user_id: UUID, person_ids: list[UUID]
) -> dict[UUID, Meeting]:
    if not person_ids:
        return {}
    rows = await db.scalars(
        select(Meeting).where(Meeting.user_id == user_id, Meeting.person_id.in_(person_ids))
    )
    return {m.person_id: m for m in rows}


async def upsert_meeting(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, values: dict[str, Any]
) -> Meeting:
    """Changes only `values`. A new meeting needs starts_at among them: the
    others change one that exists, so they update before they would insert."""
    options = {"populate_existing": True}
    changed = await db.execute(
        update(Meeting)
        .where(Meeting.user_id == user_id, Meeting.person_id == person_id)
        .values(**values, updated_at=func.now())
        .returning(Meeting),
        execution_options=options,
    )
    meeting = changed.scalar_one_or_none()
    if meeting is None:
        created = await db.execute(
            insert(Meeting)
            .values(user_id=user_id, goal_id=goal_id, person_id=person_id, **values)
            .on_conflict_do_update(
                index_elements=[Meeting.person_id],
                set_={**values, "updated_at": func.now()},
                where=Meeting.user_id == user_id,
            )
            .returning(Meeting),
            execution_options=options,
        )
        meeting = created.scalar_one()
    await db.commit()
    return meeting


async def delete_meeting(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> None:
    await db.execute(
        delete(Meeting).where(Meeting.user_id == user_id, Meeting.person_id == person_id)
    )
    await db.commit()
