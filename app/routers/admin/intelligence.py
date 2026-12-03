from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.core.errors import AppError
from app.core.settings import settings
from app.schemas.admin.intelligence import AdminFeed, AdminIntelligenceStats
from app.services.admin.service_client import AdminPeerClient, AdminPeerError

router = APIRouter(prefix="/admin/intelligence", tags=["admin-intelligence"])
_read = require_admin_permission(AdminPermission.INTEL_READ)


async def _call(*args, **kwargs):
    try:
        return await AdminPeerClient(
            base_url=settings.intelligence_base_url, audience="inroad-intelligence"
        ).request(*args, **kwargs)
    except AdminPeerError as exc:
        raise AppError(
            exc.code, "The intelligence service is unavailable.", status_code=exc.status_code
        ) from None


@router.get("/stats", response_model=AdminIntelligenceStats)
async def stats(_: AdminActor = Depends(_read)) -> AdminIntelligenceStats:
    return await _call("GET", "/internal/admin/stats", scope="admin:read")


@router.get("/users/{user_id}/feed", response_model=AdminFeed)
async def feed(user_id: UUID, _: AdminActor = Depends(_read)) -> AdminFeed:
    return await _call("GET", f"/internal/admin/users/{user_id}/feed", scope="admin:read")
