"""Read-only Phase 2 platform statistics for approved administrators."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.db.session import get_db
from app.schemas.admin.stats import (
    AdminStatsBucket,
    AdminStatsFunnel,
    AdminStatsOverview,
    AdminStatsRange,
    AdminStatsTimeseries,
    AdminTimeseriesMetric,
)
from app.services.admin import stats as stats_service

router = APIRouter(prefix="/admin/stats", tags=["admin-stats"])
_read = require_admin_permission(AdminPermission.STATS_READ)


@router.get("/overview", response_model=AdminStatsOverview)
async def overview(
    range_: AdminStatsRange = Query(default="30d", alias="range"),
    _: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminStatsOverview:
    return await stats_service.get_overview(
        db, range_=range_
    )


@router.get("/timeseries", response_model=AdminStatsTimeseries)
async def timeseries(
    metric: AdminTimeseriesMetric = Query(default="signups"),
    range_: AdminStatsRange = Query(default="30d", alias="range"),
    bucket: AdminStatsBucket = Query(default="day"),
    _: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminStatsTimeseries:
    return await stats_service.get_timeseries(
        db,
        metric=metric,
        range_=range_,
        bucket=bucket,
    )


@router.get("/funnel", response_model=AdminStatsFunnel)
async def funnel(
    range_: AdminStatsRange = Query(default="30d", alias="range"),
    _: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminStatsFunnel:
    return await stats_service.get_funnel(
        db, range_=range_
    )
