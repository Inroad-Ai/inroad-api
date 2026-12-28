"""One lookup per user. Every query filters by user_id, like the rest of db/."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile_lookup import ProfileLookup


async def get(db: AsyncSession, *, user_id: UUID) -> ProfileLookup | None:
    # The upsert below bypasses the identity map, so reload each time.
    result = await db.execute(
        select(ProfileLookup)
        .where(ProfileLookup.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def save(db: AsyncSession, *, user_id: UUID, values: dict[str, Any]) -> ProfileLookup:
    """Writes only the given columns, creating the row when there is none."""
    statement = (
        insert(ProfileLookup)
        .values(user_id=user_id, **values)
        .on_conflict_do_update(index_elements=[ProfileLookup.user_id], set_=values)
        .returning(ProfileLookup)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    await db.commit()
    return result.scalar_one()
