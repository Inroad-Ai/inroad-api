"""History, Reports and the website checks. Mounted on the founder's outreach
router (/api/goals/{goal_id}/founder)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.journeys.founder import reporting
from app.pipelines.founder_customers.schemas.reports import (
    FounderHistory,
    FounderReport,
    SiteCheck,
)

router = APIRouter()


@router.get("/history", response_model=FounderHistory)
async def get_history(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderHistory:
    """What happened in this pipeline, newest first."""
    return await reporting.read_history(db, user_id=user_id, goal_id=goal_id)


@router.get("/report", response_model=FounderReport)
async def get_report(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderReport:
    return await reporting.read_report(db, user_id=user_id, goal_id=goal_id)


@router.get("/products/{product_id}/site-check", response_model=SiteCheck)
async def get_site_check(
    goal_id: UUID,
    product_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> SiteCheck:
    """Fetches the founder's own website and checks it. Kept for an hour."""
    return await reporting.check_site(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
