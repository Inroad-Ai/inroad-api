"""Saved and followed items, in the account so they are on every device
(LLD step 12). Any journey may use them; they belong to the person, so no
goal change removes them. Following is silent: nobody is told."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import saved_items as saved_db
from app.models.saved_item import SavedItem
from app.schemas.saved import Relation, SavedItemOut, SavedKind, SavedList, SaveIn

MAX_LISTED = 500
# One person's saved and followed items together; the list shows them all.
MAX_SAVED_PER_USER = MAX_LISTED
FOLLOWABLE = frozenset({"person", "community"})


def _out(row: SavedItem) -> SavedItemOut:
    return SavedItemOut(
        kind=row.kind,  # type: ignore[arg-type]
        key=row.key,
        relation=row.relation,  # type: ignore[arg-type]
        title=row.title,
        href=row.href,
        source_url=row.source_url,
        saved_at=row.created_at,
    )


async def list_items(db: AsyncSession, *, user_id: UUID) -> SavedList:
    rows = await saved_db.list_items(db, user_id=user_id, limit=MAX_LISTED)
    total = await saved_db.count(db, user_id=user_id)
    return SavedList(items=[_out(r) for r in rows], total=total, truncated=total > len(rows))


async def save(
    db: AsyncSession, *, user_id: UUID, kind: SavedKind, key: str, body: SaveIn
) -> SavedItemOut:
    if body.relation == "followed" and kind not in FOLLOWABLE:
        raise AppError(
            "not_followable", "Only people and communities are followed.", status_code=422
        )
    await saved_db.lock_user_saves(db, user_id=user_id)
    if await saved_db.count(db, user_id=user_id) >= MAX_SAVED_PER_USER and not (
        await saved_db.exists(db, user_id=user_id, kind=kind, key=key, relation=body.relation)
    ):
        raise AppError(
            "saved_limit",
            f"You can save or follow up to {MAX_SAVED_PER_USER} items. Remove some to save more.",
            status_code=409,
            details={"limit": MAX_SAVED_PER_USER},
        )
    row = await saved_db.save(
        db, user_id=user_id, kind=kind, key=key, relation=body.relation,
        title=body.title, href=body.href, source_url=body.source_url,
    )  # fmt: skip
    await db.commit()
    return _out(row)


async def remove(
    db: AsyncSession, *, user_id: UUID, kind: SavedKind, key: str, relation: Relation
) -> None:
    """Removing what is not there is not an error: the end state is the same."""
    await saved_db.remove(db, user_id=user_id, kind=kind, key=key, relation=relation)
    await db.commit()
