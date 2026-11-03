from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.db.session import get_db
from app.schemas.admin.llm import AdminLLMUsageOverview
from app.schemas.admin.stats import AdminStatsRange
from app.services.admin import llm_usage as llm_usage_service

router = APIRouter(prefix="/admin/llm", tags=["admin-llm"])
_read = require_admin_permission(AdminPermission.STATS_READ)


@router.get("/usage", response_model=AdminLLMUsageOverview)
async def usage(
    range_: AdminStatsRange = Query(default="30d", alias="range"),
    _: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminLLMUsageOverview:
    # Aggregate telemetry reads are intentionally not audited.
    return await llm_usage_service.get_overview(db, range_=range_)
