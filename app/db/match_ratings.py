"""No RLS backstop on this database, so every query on match_ratings filters
by user_id explicitly. The rating_syncs reads across users are the sync's
own and say so in their names."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.company import Company
from app.models.match_rating import MatchRating, RatingSync


async def upsert(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    company_id: UUID,
    role_key: str,
    values: dict[str, Any],
) -> MatchRating:
    """Does not commit. A second rating of the same role replaces the first."""
    # updated_at by hand: onupdate never fires on the DO UPDATE arm.
    statement = (
        insert(MatchRating)
        .values(
            user_id=user_id, goal_id=goal_id, company_id=company_id, role_key=role_key, **values
        )
        .on_conflict_do_update(
            constraint="match_ratings_user_goal_role_key",
            set_={**values, "updated_at": func.now()},
        )
        .returning(MatchRating)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    return result.scalar_one()


async def remove(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, role_key: str
) -> None:
    await db.execute(
        delete(MatchRating).where(
            MatchRating.user_id == user_id,
            MatchRating.goal_id == goal_id,
            MatchRating.company_id == company_id,
            MatchRating.role_key == role_key,
        )
    )


async def remove_all(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> None:
    await db.execute(
        delete(MatchRating).where(MatchRating.user_id == user_id, MatchRating.goal_id == goal_id)
    )


async def for_user(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> list[tuple[MatchRating, str]]:
    """Each rating with its company's domain."""
    result = await db.execute(
        select(MatchRating, Company.domain)
        .join(Company, Company.id == MatchRating.company_id)
        .where(
            MatchRating.user_id == user_id,
            MatchRating.goal_id == goal_id,
            Company.user_id == user_id,
            Company.goal_id == goal_id,
        )
        .order_by(MatchRating.updated_at, MatchRating.id)
    )
    return [(rating, domain) for rating, domain in result.all()]


async def for_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> list[MatchRating]:
    result = await db.execute(
        select(MatchRating)
        .where(
            MatchRating.user_id == user_id,
            MatchRating.goal_id == goal_id,
            MatchRating.company_id == company_id,
        )
        .order_by(MatchRating.updated_at.desc(), MatchRating.id)
    )
    return list(result.scalars().all())


async def get_sync(db: AsyncSession, *, user_id: UUID) -> RatingSync | None:
    return await db.get(RatingSync, user_id)


async def save_sync(
    db: AsyncSession, *, user_id: UUID, ratings_hash: str, preferences: dict[str, Any]
) -> None:
    values = {"ratings_hash": ratings_hash, "preferences": preferences}
    await db.execute(
        insert(RatingSync)
        .values(user_id=user_id, **values)
        .on_conflict_do_update(
            index_elements=[RatingSync.user_id], set_={**values, "synced_at": func.now()}
        )
    )


async def forget_sync(db: AsyncSession, *, user_id: UUID) -> None:
    await db.execute(delete(RatingSync).where(RatingSync.user_id == user_id))


async def all_rating_user_ids(db: AsyncSession) -> set[UUID]:
    return set((await db.execute(select(MatchRating.user_id).distinct())).scalars())


async def all_synced_user_ids(db: AsyncSession) -> set[UUID]:
    return set((await db.execute(select(RatingSync.user_id))).scalars())
