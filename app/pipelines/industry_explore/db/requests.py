"""Each person's industry requests. Every query filters by user_id: that
filter is the authorization boundary (no RLS on this database)."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.industry_explore.models.industry_request import IndustryRequest


async def get(db: AsyncSession, *, user_id: UUID, asked: str) -> IndustryRequest | None:
    return await db.scalar(
        select(IndustryRequest).where(
            IndustryRequest.user_id == user_id, IndustryRequest.asked == asked
        )
    )


async def count_created(db: AsyncSession, *, user_id: UUID) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(IndustryRequest)
            .where(IndustryRequest.user_id == user_id, IndustryRequest.outcome == "created")
        )
        or 0
    )


async def record(
    db: AsyncSession,
    *,
    user_id: UUID,
    asked: str,
    slug: str,
    outcome: str,
    words: str | None = None,
    location: str | None = None,
) -> None:
    await db.execute(
        insert(IndustryRequest)
        .values(
            user_id=user_id,
            asked=asked,
            slug=slug,
            outcome=outcome,
            words=words,
            location=location,
        )
        .on_conflict_do_nothing(constraint="explore_industry_requests_user_asked_key")
    )
    await db.commit()


async def touch(db: AsyncSession, *, user_id: UUID, asked: str) -> None:
    """Searched again: back at the top of the history, and shown if hidden.
    The statement's own time, so it sorts above rows written earlier in the
    same transaction."""
    await db.execute(
        update(IndustryRequest)
        .where(IndustryRequest.user_id == user_id, IndustryRequest.asked == asked)
        .values(last_asked_at=func.clock_timestamp(), hidden_at=None)
    )
    await db.commit()


async def mark_retried(db: AsyncSession, *, user_id: UUID, asked: str) -> None:
    await db.execute(
        update(IndustryRequest)
        .where(IndustryRequest.user_id == user_id, IndustryRequest.asked == asked)
        .values(retries=IndustryRequest.retries + 1, retried_at=func.now())
    )
    await db.commit()


async def history(db: AsyncSession, *, user_id: UUID, limit: int) -> list[IndustryRequest]:
    rows = await db.scalars(
        select(IndustryRequest)
        .where(IndustryRequest.user_id == user_id, IndustryRequest.hidden_at.is_(None))
        .order_by(IndustryRequest.last_asked_at.desc())
        .limit(limit)
    )
    return list(rows)


async def hide(db: AsyncSession, *, user_id: UUID, request_id: UUID) -> bool:
    result = await db.execute(
        update(IndustryRequest)
        .where(
            IndustryRequest.user_id == user_id,
            IndustryRequest.id == request_id,
            IndustryRequest.hidden_at.is_(None),
        )
        .values(hidden_at=func.now())
    )
    await db.commit()
    return bool(result.rowcount)
