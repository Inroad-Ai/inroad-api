"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.companies import domain_search_pattern
from app.models.company import Company
from app.models.research_run import ResearchRun


async def upsert_research_run(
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
    values = {
        "raw_response": raw_response,
        "partial": partial,
        "from_cache": from_cache,
        "elapsed_ms": elapsed_ms,
        "created_at": func.clock_timestamp(),
    }
    statement = (
        insert(ResearchRun)
        .values(user_id=user_id, company_id=company_id, **values)
        .on_conflict_do_update(
            constraint="research_runs_user_company_key",
            set_=values,
        )
        .returning(ResearchRun)
    )
    result = await db.execute(statement, execution_options={"populate_existing": True})
    return result.scalar_one()


async def list_research_runs(
    db: AsyncSession, *, user_id: UUID, company_id: UUID, limit: int
) -> tuple[list[ResearchRun], int]:
    """Newest first, capped at `limit`, plus the total count for the company."""
    filters = [ResearchRun.company_id == company_id, ResearchRun.user_id == user_id]

    total = await db.scalar(select(func.count()).select_from(ResearchRun).where(*filters))

    result = await db.execute(
        select(ResearchRun).where(*filters).order_by(ResearchRun.created_at.desc()).limit(limit)
    )
    return list(result.scalars().all()), total or 0


async def list_latest_research_runs(
    db: AsyncSession, *, user_id: UUID, offset: int, limit: int, search: str | None = None
) -> tuple[list[tuple[ResearchRun, str]], int]:
    filters = [ResearchRun.user_id == user_id, Company.user_id == user_id]
    if search and search.strip():
        filters.append(Company.domain.ilike(domain_search_pattern(search.strip()), escape="\\"))

    latest = (
        select(ResearchRun, Company.domain)
        .join(Company, Company.id == ResearchRun.company_id)
        .where(*filters)
    )
    total = await db.scalar(
        select(func.count())
        .select_from(ResearchRun)
        .join(Company, Company.id == ResearchRun.company_id)
        .where(*filters)
    )
    result = await db.execute(
        latest.order_by(ResearchRun.created_at.desc(), ResearchRun.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return [(run, domain) for run, domain in result.all()], total or 0
