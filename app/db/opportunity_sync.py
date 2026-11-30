"""State of the opportunity sync with inroad-intelligence. The cross-user
reads here are the sync's own and say so in their names; nothing user-facing
calls them."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.opportunity_sync import OpportunitySnapshot, SyncCursor
from app.models.user_settings import UserSettings


async def is_opted_in(db: AsyncSession, *, user_id: UUID) -> bool:
    query = select(UserSettings.opportunity_alerts_enabled).where(UserSettings.user_id == user_id)
    return bool((await db.execute(query)).scalar_one_or_none())


async def all_opted_in_user_ids(db: AsyncSession) -> set[UUID]:
    query = select(UserSettings.user_id).where(UserSettings.opportunity_alerts_enabled)
    return set((await db.execute(query)).scalars())


async def all_snapshot_hashes(db: AsyncSession) -> dict[UUID, str]:
    rows = await db.execute(select(OpportunitySnapshot.user_id, OpportunitySnapshot.snapshot_hash))
    return {user_id: snapshot_hash for user_id, snapshot_hash in rows.all()}


async def save_snapshot(db: AsyncSession, *, user_id: UUID, snapshot_hash: str) -> None:
    statement = insert(OpportunitySnapshot).values(user_id=user_id, snapshot_hash=snapshot_hash)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[OpportunitySnapshot.user_id],
            set_={"snapshot_hash": snapshot_hash, "pushed_at": func.now()},
        )
    )


async def forget_snapshot(db: AsyncSession, *, user_id: UUID) -> None:
    await db.execute(delete(OpportunitySnapshot).where(OpportunitySnapshot.user_id == user_id))


async def get_cursor(db: AsyncSession, *, name: str) -> str | None:
    cursor: str | None = await db.scalar(select(SyncCursor.cursor).where(SyncCursor.name == name))
    return cursor


async def set_cursor(db: AsyncSession, *, name: str, cursor: str) -> None:
    statement = insert(SyncCursor).values(name=name, cursor=cursor)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[SyncCursor.name], set_={"cursor": cursor, "updated_at": func.now()}
        )
    )
