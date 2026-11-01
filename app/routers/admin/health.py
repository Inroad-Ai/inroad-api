from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.core.settings import settings
from app.db.session import get_db
from app.schemas.admin.health import AdminHealthHistory, AdminHealthSample, AdminQueueStatus
from app.services.admin import health as health_service

router = APIRouter(prefix="/admin", tags=["admin-health"])
_read = require_admin_permission(AdminPermission.HEALTH_READ)


@router.get("/health", response_model=list[AdminHealthSample])
async def latest_health(
    _: AdminActor = Depends(_read), db: AsyncSession = Depends(get_db)
) -> list[AdminHealthSample]:
    return await health_service.latest(db)


@router.get("/health/history", response_model=AdminHealthHistory)
async def health_history(
    service: str = Query(..., min_length=1, max_length=64),
    range_: Literal["24h", "7d", "30d"] = Query("24h", alias="range"),
    _: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminHealthHistory:
    return await health_service.history(db, service=service, range_=range_)


@router.get("/queues", response_model=list[AdminQueueStatus])
async def queue_status(_: AdminActor = Depends(_read)) -> list[AdminQueueStatus]:
    return await health_service.queues(
        [
            settings.arq_queue_name,
            settings.admin_arq_queue_name,
            settings.sourcing_queue_name,
            settings.intelligence_queue_name,
        ]
    )
