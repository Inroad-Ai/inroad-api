from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission, require_admin_write
from app.core.admin_permissions import AdminPermission
from app.db.session import get_db
from app.schemas.admin.jobs import AdminJobAccepted
from app.schemas.admin.users import AdminUserActionIn
from app.services.admin import jobs as jobs_service
from app.services.admin import user_actions

router = APIRouter(prefix="/admin/users", tags=["admin-users"])
_read = require_admin_permission(AdminPermission.USERS_READ)
_force_logout = require_admin_permission(AdminPermission.USERS_FORCE_LOGOUT)
_disable = require_admin_permission(AdminPermission.USERS_DISABLE)
_enable = require_admin_permission(AdminPermission.USERS_ENABLE)
_export = require_admin_permission(AdminPermission.USERS_EXPORT)
_delete = require_admin_permission(AdminPermission.USERS_DELETE)


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.post("/{user_id}/force-logout", status_code=204)
async def force_logout(
    request: Request,
    user_id: UUID,
    body: AdminUserActionIn,
    actor: AdminActor = Depends(_force_logout),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> None:
    await user_actions.force_logout(
        db,
        actor=actor,
        user_id=user_id,
        reason=body.reason,
        note=body.note,
        request_id=_request_id(request),
    )


@router.post("/{user_id}/disable", status_code=204)
async def disable(
    request: Request,
    user_id: UUID,
    body: AdminUserActionIn,
    actor: AdminActor = Depends(_disable),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> None:
    await user_actions.set_disabled(
        db,
        actor=actor,
        user_id=user_id,
        disabled=True,
        reason=body.reason,
        note=body.note,
        confirm=body.confirm,
        request_id=_request_id(request),
    )


@router.post("/{user_id}/enable", status_code=204)
async def enable(
    request: Request,
    user_id: UUID,
    body: AdminUserActionIn,
    actor: AdminActor = Depends(_enable),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> None:
    await user_actions.set_disabled(
        db,
        actor=actor,
        user_id=user_id,
        disabled=False,
        reason=body.reason,
        note=body.note,
        confirm=None,
        request_id=_request_id(request),
    )


@router.post(
    "/{user_id}/export", response_model=AdminJobAccepted, status_code=status.HTTP_202_ACCEPTED
)
async def export_user(
    request: Request,
    user_id: UUID,
    body: AdminUserActionIn,
    actor: AdminActor = Depends(_export),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminJobAccepted:
    job = await jobs_service.create_export(
        db,
        actor=actor,
        user_id=user_id,
        reason=body.reason,
        note=body.note,
        request_id=_request_id(request),
    )
    return AdminJobAccepted(job_id=job.id, status=job.status)


@router.post(
    "/{user_id}/delete", response_model=AdminJobAccepted, status_code=status.HTTP_202_ACCEPTED
)
async def delete_user(
    request: Request,
    user_id: UUID,
    body: AdminUserActionIn,
    actor: AdminActor = Depends(_delete),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminJobAccepted:
    job = await jobs_service.create_delete(
        db,
        actor=actor,
        user_id=user_id,
        reason=body.reason,
        note=body.note,
        confirm=body.confirm,
        request_id=_request_id(request),
    )
    return AdminJobAccepted(job_id=job.id, status=job.status)
