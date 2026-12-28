"""Saved and followed items. No RLS backstop on this database, so every
query here filters by user_id explicitly: that filter is the authorization
boundary."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.saved_item import SavedItem


async def list_items(db: AsyncSession, *, user_id: UUID, limit: int) -> list[SavedItem]:
    rows = await db.scalars(
        select(SavedItem)
        .where(SavedItem.user_id == user_id)
        .order_by(SavedItem.created_at.desc(), SavedItem.id)
        .limit(limit)
    )
    return list(rows)


async def lock_user_saves(db: AsyncSession, *, user_id: UUID) -> None:
    """Serialises saves for one user until the transaction ends, so two saves
    at once cannot both pass the cap."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"saved:{user_id}", 0)))
    )


async def count(db: AsyncSession, *, user_id: UUID) -> int:
    return (
        await db.scalar(
            select(func.count()).select_from(SavedItem).where(SavedItem.user_id == user_id)
        )
        or 0
    )


async def exists(db: AsyncSession, *, user_id: UUID, kind: str, key: str, relation: str) -> bool:
    found = await db.scalar(
        select(SavedItem.id).where(
            SavedItem.user_id == user_id,
            SavedItem.kind == kind,
            SavedItem.key == key,
            SavedItem.relation == relation,
        )
    )
    return found is not None


async def save(
    db: AsyncSession,
    *,
    user_id: UUID,
    kind: str,
    key: str,
    relation: str,
    title: str,
    href: str,
    source_url: str | None = None,
) -> SavedItem:
    """Saving again changes nothing and returns the first row."""
    await db.execute(
        insert(SavedItem)
        .values(
            user_id=user_id,
            kind=kind,
            key=key,
            relation=relation,
            title=title,
            href=href,
            source_url=source_url,
        )
        .on_conflict_do_nothing(constraint="saved_items_user_item_key")
    )
    row = await db.scalar(
        select(SavedItem).where(
            SavedItem.user_id == user_id,
            SavedItem.kind == kind,
            SavedItem.key == key,
            SavedItem.relation == relation,
        )
    )
    if row is None:  # pragma: no cover - the insert or the old row exists
        raise RuntimeError("saved item missing after insert")
    return row


async def remove(db: AsyncSession, *, user_id: UUID, kind: str, key: str, relation: str) -> bool:
    result = await db.execute(
        delete(SavedItem).where(
            SavedItem.user_id == user_id,
            SavedItem.kind == kind,
            SavedItem.key == key,
            SavedItem.relation == relation,
        )
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]
