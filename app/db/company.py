"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience.

db/companies.py is the Supabase/PostgREST version this replaces; it stays
until research_runs migrates, since the research write path still uses it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.company import Company
from app.schemas.company import CompanySort

_SORT_TO_COLUMN = {
    CompanySort.updated_desc: Company.updated_at.desc(),
    CompanySort.updated_asc: Company.updated_at.asc(),
    CompanySort.created_desc: Company.created_at.desc(),
    CompanySort.created_asc: Company.created_at.asc(),
    CompanySort.domain_asc: Company.domain.asc(),
    CompanySort.domain_desc: Company.domain.desc(),
}

# Backslash-escape LIKE's own wildcards so a domain containing "_" matches
# literally rather than as "any character".
_LIKE_ESCAPE = "\\"


def _like_pattern(search: str) -> str:
    escaped = (
        search.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", f"{_LIKE_ESCAPE}%")
        .replace("_", f"{_LIKE_ESCAPE}_")
    )
    return f"%{escaped}%"


async def list_companies(
    db: AsyncSession,
    *,
    user_id: UUID,
    search: Optional[str],
    stage: Optional[str],
    sort: CompanySort,
    page: int,
    page_size: int,
) -> tuple[list[Company], int]:
    """Returns (rows, total_count) for one page of the caller's companies."""
    filters = [Company.user_id == user_id]
    if search:
        filters.append(Company.domain.ilike(_like_pattern(search), escape=_LIKE_ESCAPE))
    if stage:
        filters.append(Company.stage == stage)

    total = await db.scalar(select(func.count()).select_from(Company).where(*filters))

    result = await db.execute(
        select(Company)
        .where(*filters)
        .order_by(_SORT_TO_COLUMN[sort])
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return list(result.scalars().all()), total or 0


async def get_company(
    db: AsyncSession, *, user_id: UUID, company_id: UUID
) -> Optional[Company]:
    """None whether the row is missing or just someone else's: a guessed id
    must not confirm another user's data exists."""
    result = await db.execute(
        select(Company).where(Company.id == company_id, Company.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def update_company(
    db: AsyncSession, *, user_id: UUID, company_id: UUID, values: dict[str, Any]
) -> Optional[Company]:
    """None rather than raising when the row isn't the caller's, so callers
    can phrase their own 404. user_id is in the WHERE clause, not just checked
    beforehand, so the write itself can't cross accounts."""
    statement = (
        update(Company)
        .where(Company.id == company_id, Company.user_id == user_id)
        .values(**values, updated_at=func.now())
        .returning(Company)
    )
    # Without populate_existing, RETURNING hands back the identity map's
    # pre-update instance and the change appears to no-op.
    result = await db.execute(statement, execution_options={"populate_existing": True})
    company = result.scalar_one_or_none()
    await db.commit()
    return company


async def list_stage_rows_for_overview(
    db: AsyncSession, *, user_id: UUID
) -> list[tuple[str, Optional[datetime], datetime]]:
    """Every row's stage/contacted_at/created_at in one round trip; the
    service aggregates in memory rather than one count query per bucket."""
    result = await db.execute(
        select(Company.stage, Company.contacted_at, Company.created_at).where(
            Company.user_id == user_id
        )
    )
    return [tuple(row) for row in result.all()]
