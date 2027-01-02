"""Meetings. Every query filters by user_id: that filter is the authorization
boundary."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import any_, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outreach_draft import OutreachDraft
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


async def first_sends(
    db: AsyncSession, *, user_id: UUID, person_ids: list[UUID]
) -> dict[UUID, datetime]:
    """When the first message still on record went to each person."""
    if not person_ids:
        return {}
    rows = await db.execute(
        select(OutreachDraft.person_id, func.min(OutreachDraft.sent_at))
        .where(
            OutreachDraft.user_id == user_id,
            # One array, not a value per person: a statement takes 32,767 values at most.
            OutreachDraft.person_id == any_(person_ids),
            OutreachDraft.sent_at.is_not(None),
        )
        .group_by(OutreachDraft.person_id)
    )
    return {person_id: sent_at for person_id, sent_at in rows}


async def unsent_email_drafts(
    db: AsyncSession, *, user_id: UUID, person_ids: list[UUID]
) -> set[UUID]:
    """Who has an email written to them that has not been sent."""
    if not person_ids:
        return set()
    rows = await db.scalars(
        select(OutreachDraft.person_id).where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.person_id.in_(person_ids),
            OutreachDraft.channel == "email",
            OutreachDraft.sent_at.is_(None),
        )
    )
    return set(rows)
