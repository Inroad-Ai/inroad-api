from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission, require_admin_write
from app.core.admin_permissions import AdminPermission
from app.db.admin import admin_users
from app.db.session import get_db
from app.schemas.admin.admins import AdminInviteIn, AdminItem, AdminUpdateIn
from app.services.admin import admins as admins_service

router = APIRouter(prefix="/admin/admins", tags=["admin-admins"])
_manage = require_admin_permission(AdminPermission.ADMINS_MANAGE)


@router.get("", response_model=list[AdminItem])
async def list_admins(
    _: AdminActor = Depends(_manage), db: AsyncSession = Depends(get_db)
) -> list[AdminItem]:
    return await admin_users.list_all(db)


@router.post("", response_model=AdminItem, status_code=status.HTTP_201_CREATED)
async def invite_admin(
    request: Request,
    body: AdminInviteIn,
    actor: AdminActor = Depends(_manage),
    __: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminItem:
    return await admins_service.invite(
        db,
        actor=actor,
        email=body.email,
        name=body.name,
        role=body.role,
        reason=body.reason,
        note=body.note,
        request_id=getattr(request.state, "request_id", None),
    )


@router.patch("/{admin_id}", response_model=AdminItem)
async def update_admin(
    request: Request,
    admin_id: UUID,
    body: AdminUpdateIn,
    actor: AdminActor = Depends(_manage),
    __: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminItem:
    return await admins_service.update(
        db,
        actor=actor,
        admin_id=admin_id,
        role=body.role,
        status=body.status,
        reason=body.reason,
        note=body.note,
        request_id=getattr(request.state, "request_id", None),
    )
