"""HTTP layer for the job board endpoint."""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.job import JobListResponse
from app.services import jobs as jobs_service

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("", response_model=JobListResponse)
async def list_jobs(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    search: Optional[str] = Query(
        default=None, max_length=253, description="Substring match on title or company name"
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> JobListResponse:
    """Shared pool: every signed-in user sees the same board, not just jobs
    surfaced by their own research."""
    return await jobs_service.list_jobs(db, search=search, page=page, page_size=page_size)
