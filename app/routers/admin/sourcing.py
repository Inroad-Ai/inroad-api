from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome
from app.core.admin_auth import AdminActor, require_admin_permission, require_admin_write
from app.core.admin_permissions import AdminPermission
from app.core.errors import AppError
from app.core.settings import settings
from app.db.admin import audit_events
from app.db.session import get_db
from app.schemas.admin.phase3 import (
    AdminQueuedAction,
    AdminSourceActionIn,
    AdminSourcingSource,
    AdminSourcingSourcePage,
    AdminSourcingStats,
)
from app.services.admin.service_client import AdminPeerClient, AdminPeerError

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


async def _write_action(
    *,
    request: Request,
    db: AsyncSession,
    actor: AdminActor,
    source_id: UUID,
    action: AdminAuditAction,
    path: str,
    body: AdminSourceActionIn,
) -> dict:
    try:
        response = await _client().request(
            "POST",
            path,
            scope="admin:write",
            json_body={"confirm": body.confirm} if body.confirm is not None else None,
            actor_id=str(actor.user.id),
            reason=body.reason.value,
        )
    except AdminPeerError as exc:
        await audit_events.record(
            db,
            action=action,
            outcome=AdminAuditOutcome.FAILED,
            admin_user_id=actor.user.id,
            target_type="source",
            target_id=str(source_id),
            reason=body.reason,
            note=body.note,
            request_id=getattr(request.state, "request_id", None),
            details={"error_code": exc.code},
        )
        await db.commit()
        raise AppError(
            exc.code, "The sourcing service is unavailable.", status_code=exc.status_code
        ) from None
    await audit_events.record(
        db,
        action=action,
        admin_user_id=actor.user.id,
        target_type="source",
        target_id=str(source_id),
        reason=body.reason,
        note=body.note,
        request_id=getattr(request.state, "request_id", None),
        details={"operation": action.value},
    )
    await db.commit()
    return response


@router.post("/sources/{source_id}/pause", response_model=AdminSourcingSource)
async def pause_source(
    source_id: UUID,
    body: AdminSourceActionIn,
    request: Request,
    actor: AdminActor = Depends(_pause),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminSourcingSource:
    return await _write_action(
        request=request,
        db=db,
        actor=actor,
        source_id=source_id,
        action=AdminAuditAction.SOURCING_PAUSE_SOURCE,
        path=f"/internal/admin/sources/{source_id}/pause",
        body=body,
    )


@router.post("/sources/{source_id}/resume", response_model=AdminSourcingSource)
async def resume_source(
    source_id: UUID,
    body: AdminSourceActionIn,
    request: Request,
    actor: AdminActor = Depends(_resume),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminSourcingSource:
    return await _write_action(
        request=request,
        db=db,
        actor=actor,
        source_id=source_id,
        action=AdminAuditAction.SOURCING_RESUME_SOURCE,
        path=f"/internal/admin/sources/{source_id}/resume",
        body=body,
    )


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
    response = await _write_action(
        request=request,
        db=db,
        actor=actor,
        source_id=source_id,
        action=AdminAuditAction.SOURCING_TRIGGER_SCAN,
        path=f"/internal/admin/sources/{source_id}/scan",
        body=body,
    )
    return AdminQueuedAction.model_validate(response)
