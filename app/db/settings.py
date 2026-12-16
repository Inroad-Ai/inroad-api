"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user_settings import UserSettings


async def get_settings_by_user_id(db: AsyncSession, *, user_id: UUID) -> UserSettings | None:
    result = await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))
    return result.scalar_one_or_none()


async def upsert_settings(
    db: AsyncSession, *, user_id: UUID, values: dict[str, Any]
) -> UserSettings:
    """Sets only the given columns; the rest keep their stored or default
    values."""
    # ON CONFLICT targets the unique user_id, which is also what scopes the
    # update - a caller can only ever touch their own row.
    # updated_at is set by hand because onupdate=now() never fires on the DO
    # UPDATE arm of an upsert.
    statement = (
        insert(UserSettings)
        .values(user_id=user_id, **values)
        .on_conflict_do_update(
            index_elements=[UserSettings.user_id],
            set_={**values, "updated_at": func.now()},
        )
        .returning(UserSettings)
    )
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and a save appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    await db.commit()
    return result.scalar_one()


async def users_without_daily_review(db: AsyncSession) -> set[UUID]:
    """Everyone who turned the daily review off: for the system job only."""
    rows = await db.scalars(
        select(UserSettings.user_id).where(UserSettings.daily_review_enabled.is_(False))
    )
    return set(rows)
