"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import cast, func, null, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile import Profile


async def get_profile_by_user_id(db: AsyncSession, *, user_id: UUID) -> Profile | None:
    result = await db.execute(select(Profile).where(Profile.user_id == user_id))
    return result.scalar_one_or_none()


async def upsert_profile(db: AsyncSession, *, user_id: UUID, values: dict[str, Any]) -> Profile:
    # ON CONFLICT targets the unique user_id, which is also what scopes the
    # update - a caller can only ever touch their own row.
    # updated_at is set by hand because onupdate=now() never fires on the DO
    # UPDATE arm of an upsert.
    # A bare None would be stored as a JSON null, not SQL NULL.
    if "career_arc_parsed_json" in values and values["career_arc_parsed_json"] is None:
        values = {**values, "career_arc_parsed_json": null()}
    insert_statement = insert(Profile).values(user_id=user_id, **values)
    update_values = {**values, "updated_at": func.now()}
    if "resume_parsed_json" in values:
        stored_resume = func.coalesce(Profile.resume_parsed_json, cast({}, JSONB))
        update_values["resume_parsed_json"] = stored_resume.op("||")(
            insert_statement.excluded.resume_parsed_json
        )

    statement = insert_statement.on_conflict_do_update(
        index_elements=[Profile.user_id],
        set_=update_values,
    ).returning(Profile)
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and a save appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    await db.commit()
    return result.scalar_one()


async def update_career_arc(
    db: AsyncSession, *, user_id: UUID, document: dict[str, Any]
) -> Profile:
    statement = (
        update(Profile)
        .where(Profile.user_id == user_id)
        .values(career_arc_parsed_json=document, updated_at=func.now())
        .returning(Profile)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    await db.commit()
    return result.scalar_one()


async def update_profile_fields(
    db: AsyncSession, *, user_id: UUID, values: dict[str, Any]
) -> Profile | None:
    """Changes only the given columns of an existing profile (an upsert would
    need every required column). None when the user has no profile."""
    statement = (
        update(Profile)
        .where(Profile.user_id == user_id)
        .values(**values, updated_at=func.now())
        .returning(Profile)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    await db.commit()
    return result.scalar_one_or_none()
