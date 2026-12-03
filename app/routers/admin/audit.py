from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.db.session import get_db
from app.schemas.admin.audit import AdminAuditPage
from app.services.admin import audit as audit_service

router = APIRouter(prefix="/admin", tags=["admin-audit"])
_read = require_admin_permission(AdminPermission.AUDIT_READ_OWN)


@router.get("/audit", response_model=AdminAuditPage)
async def list_audit(
    request: Request,
    admin_user_id: UUID | None = None,
    action: str | None = Query(default=None, max_length=100),
    target_user_id: UUID | None = None,
    email: str | None = Query(default=None, min_length=3, max_length=320),
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminAuditPage:
    return await audit_service.list_audit_events(
        db,
        actor=actor,
        request_id=getattr(request.state, "request_id", None),
        admin_user_id=admin_user_id,
        action=action,
        target_user_id=target_user_id,
        email=email,
        cursor=cursor,
        limit=limit,
    )
