"""Business logic for the shared job board."""

from __future__ import annotations

from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import jobs as jobs_db
from app.schemas.job import JobListResponse, JobOut


async def list_jobs(
    db: AsyncSession, *, search: Optional[str], page: int, page_size: int
) -> JobListResponse:
    rows, total = await jobs_db.list_jobs(db, search=search, page=page, page_size=page_size)
    return JobListResponse(
        items=[JobOut.model_validate(row) for row in rows],
        page=page,
        page_size=page_size,
        total=total,
    )
