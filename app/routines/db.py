from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user_settings import UserSettings


@dataclass(frozen=True)
class Routine:
    user_id: UUID
    hour: int
    timezone: str
    daily_limit: int
    last_run_at: datetime | None


async def enabled_routines(db: AsyncSession) -> list[Routine]:
    """Every user who switched the routine on: for the system job only."""
    rows = await db.execute(
        select(
            UserSettings.user_id,
            UserSettings.routine_hour,
            UserSettings.timezone,
            UserSettings.routine_daily_limit,
            UserSettings.routine_last_run_at,
        )
        .where(UserSettings.routine_enabled.is_(True))
        .order_by(UserSettings.user_id)
    )
    return [Routine(*row) for row in rows.all()]


async def mark_ran(db: AsyncSession, *, user_id: UUID, at: datetime) -> None:
    await db.execute(
        update(UserSettings).where(UserSettings.user_id == user_id).values(routine_last_run_at=at)
    )
    await db.commit()
