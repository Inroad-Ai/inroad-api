from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor, require_admin_permission, require_admin_write
from app.core.admin_permissions import AdminPermission
from app.core.errors import AppError
from app.core.settings import settings
from app.db.session import get_db
from app.schemas.admin.sourcing import (
    AdminQueuedAction,
    AdminSourceActionIn,
    AdminSourcingSource,
    AdminSourcingSourcePage,
    AdminSourcingStats,
)
from app.services.admin.service_client import AdminPeerClient, AdminPeerError
from app.services.admin.source_actions import run_source_action

router = APIRouter(prefix="/admin/sourcing", tags=["admin-sourcing"])
_read = require_admin_permission(AdminPermission.SOURCING_READ)
_pause = require_admin_permission(AdminPermission.SOURCING_PAUSE_SOURCE)
_resume = require_admin_permission(AdminPermission.SOURCING_RESUME_SOURCE)
_scan = require_admin_permission(AdminPermission.SOURCING_TRIGGER_SCAN)


def _client() -> AdminPeerClient:
    return AdminPeerClient(base_url=settings.sourcing_base_url, audience="inroad-sourcing")


async def _call(*args, **kwargs):
    try:
        return await _client().request(*args, **kwargs)
    except AdminPeerError as exc:
        raise AppError(
            exc.code, "The sourcing service is unavailable.", status_code=exc.status_code
        ) from None


@router.get("/stats", response_model=AdminSourcingStats)
async def stats(
    range: str = Query("30d", pattern="^(7d|30d|90d)$"),
    _: AdminActor = Depends(_read),
) -> AdminSourcingStats:
    return await _call("GET", "/internal/admin/stats", scope="admin:read", params={"range": range})


@router.get("/sources", response_model=AdminSourcingSourcePage)
async def sources(
    provider: str | None = None,
    failing: bool = False,
    cursor: str | None = None,
    limit: int = Query(25, ge=1, le=100),
    _: AdminActor = Depends(_read),
) -> AdminSourcingSourcePage:
    return await _call(
        "GET",
        "/internal/admin/sources",
        scope="admin:read",
        params={
            "provider": provider,
            "failing": failing,
            "cursor": cursor,
            "limit": limit,
        },
    )


@router.post("/sources/{source_id}/pause", response_model=AdminSourcingSource)
async def pause_source(
    source_id: UUID,
    body: AdminSourceActionIn,
    request: Request,
    actor: AdminActor = Depends(_pause),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminSourcingSource:
    result = await run_source_action(
        db,
        actor=actor,
        source_id=source_id,
        action=AdminAuditAction.SOURCING_PAUSE_SOURCE,
        operation="pause",
        body=body,
        request_id=getattr(request.state, "request_id", None),
    )
    return AdminSourcingSource.model_validate(result)


@router.post("/sources/{source_id}/resume", response_model=AdminSourcingSource)
async def resume_source(
    source_id: UUID,
    body: AdminSourceActionIn,
    request: Request,
    actor: AdminActor = Depends(_resume),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminSourcingSource:
    result = await run_source_action(
        db,
        actor=actor,
        source_id=source_id,
        action=AdminAuditAction.SOURCING_RESUME_SOURCE,
        operation="resume",
        body=body,
        request_id=getattr(request.state, "request_id", None),
    )
    return AdminSourcingSource.model_validate(result)


@router.post(
    "/sources/{source_id}/scan",
    response_model=AdminQueuedAction,
    status_code=status.HTTP_202_ACCEPTED,
)
async def scan_source(
    source_id: UUID,
    body: AdminSourceActionIn,
    request: Request,
    actor: AdminActor = Depends(_scan),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminQueuedAction:
    response = await run_source_action(
        db,
        actor=actor,
        source_id=source_id,
        action=AdminAuditAction.SOURCING_TRIGGER_SCAN,
        operation="scan",
        body=body,
        request_id=getattr(request.state, "request_id", None),
    )
    return AdminQueuedAction.model_validate(response)
