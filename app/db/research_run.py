"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.research_run import ResearchRun


async def insert_research_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    company_id: UUID,
    raw_response: dict[str, Any],
    partial: bool,
    from_cache: bool,
    elapsed_ms: int,
) -> ResearchRun:
    """Does not commit: the caller pairs this with the company upsert and
    commits both together."""
    run = ResearchRun(
        user_id=user_id,
        company_id=company_id,
        raw_response=raw_response,
        partial=partial,
        from_cache=from_cache,
        elapsed_ms=elapsed_ms,
    )
    db.add(run)
    await db.flush()
    return run


async def list_research_runs(
    db: AsyncSession, *, user_id: UUID, company_id: UUID, limit: int
) -> tuple[list[ResearchRun], int]:
    """Newest first, capped at `limit`, plus the total count for the company."""
    filters = [ResearchRun.company_id == company_id, ResearchRun.user_id == user_id]

    total = await db.scalar(select(func.count()).select_from(ResearchRun).where(*filters))

    result = await db.execute(
        select(ResearchRun)
        .where(*filters)
        .order_by(ResearchRun.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all()), total or 0
