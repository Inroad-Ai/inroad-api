from __future__ import annotations

from datetime import UTC

from fastapi import APIRouter, Depends

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission, permissions_for
from app.schemas.admin.auth import AdminMeResponse

router = APIRouter(prefix="/admin", tags=["admin"])
_require_me = require_admin_permission(AdminPermission.ADMIN_ME_READ)


@router.get("/me", response_model=AdminMeResponse)
async def me(
    actor: AdminActor = Depends(_require_me),
) -> AdminMeResponse:
    return AdminMeResponse(
        id=actor.user.id,
        email=actor.user.email,
        role=actor.user.role,
        permissions=permissions_for(actor.user.role),
        session_expires_at=actor.session_expires_at.astimezone(UTC),
    )
