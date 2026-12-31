"""Pages found by a person's name. Every query filters by user_id, except the
purge, which removes everyone's unanswered pages once they are old."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile_name_match import ProfileNameMatch

_LIMIT = 200


async def list_kept(
    db: AsyncSession, *, user_id: UUID, suggested_since: datetime
) -> list[ProfileNameMatch]:
    """Pages waiting for an answer and pages they said yes to, oldest first."""
    result = await db.execute(
        select(ProfileNameMatch)
        .where(
            ProfileNameMatch.user_id == user_id,
            (ProfileNameMatch.status == "confirmed")
            | (
                (ProfileNameMatch.status == "suggested")
                & (ProfileNameMatch.found_at >= suggested_since)
            ),
        )
        .order_by(ProfileNameMatch.found_at, ProfileNameMatch.id)
        .limit(_LIMIT)
        .execution_options(populate_existing=True)
    )
    return list(result.scalars())


async def add(db: AsyncSession, *, user_id: UUID, rows: Sequence[dict[str, Any]]) -> None:
    """A page already answered, or still waiting, is left as it is."""
    if rows:
        await db.execute(
            insert(ProfileNameMatch)
            .values([{"user_id": user_id, "status": "suggested", **row} for row in rows])
            .on_conflict_do_nothing(constraint="profile_name_matches_user_url_key")
        )
    await db.commit()


async def confirm(db: AsyncSession, *, user_id: UUID, ids: Sequence[UUID]) -> None:
    await db.execute(
        update(ProfileNameMatch)
        .where(
            ProfileNameMatch.user_id == user_id,
            ProfileNameMatch.id.in_(ids),
            ProfileNameMatch.status == "suggested",
        )
        .values(status="confirmed")
    )
    await db.commit()


async def refuse(db: AsyncSession, *, user_id: UUID, ids: Sequence[UUID]) -> None:
    """What the page said is dropped: it may be about someone else."""
    await db.execute(
        update(ProfileNameMatch)
        .where(ProfileNameMatch.user_id == user_id, ProfileNameMatch.id.in_(ids))
        .values(status="refused", url=None, title=None, reason=None)
    )
    await db.commit()


async def purge_unanswered(db: AsyncSession, *, before: datetime) -> int:
    result = await db.execute(
        delete(ProfileNameMatch).where(
            ProfileNameMatch.status == "suggested", ProfileNameMatch.found_at < before
        )
    )
    await db.commit()
    return result.rowcount or 0
