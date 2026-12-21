"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.research_run import ResearchRun


async def insert_research_run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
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
        goal_id=goal_id,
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
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, limit: int
) -> tuple[list[ResearchRun], int]:
    """Newest first, capped at `limit`, plus the total count for the company."""
    filters = [
        ResearchRun.company_id == company_id,
        ResearchRun.user_id == user_id,
        ResearchRun.goal_id == goal_id,
    ]

    total = await db.scalar(select(func.count()).select_from(ResearchRun).where(*filters))

    result = await db.execute(
        select(ResearchRun).where(*filters).order_by(ResearchRun.created_at.desc()).limit(limit)
    )
    return list(result.scalars().all()), total or 0


async def latest_raw_by_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_ids: list[UUID]
) -> dict[UUID, dict]:
    """Each company's newest research_runs.raw_response, for the caller only."""
    if not company_ids:
        return {}
    rows = await db.execute(
        select(ResearchRun.company_id, ResearchRun.raw_response)
        .where(
            ResearchRun.user_id == user_id,
            ResearchRun.goal_id == goal_id,
            ResearchRun.company_id.in_(company_ids),
        )
        .order_by(ResearchRun.company_id, ResearchRun.created_at.desc())
        .ext(distinct_on(ResearchRun.company_id))
    )
    return {company_id: raw for company_id, raw in rows.all()}
