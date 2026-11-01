from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.core.errors import AppError
from app.core.settings import settings
from app.schemas.admin.phase3 import AdminSourcingSourcePage, AdminSourcingStats
from app.services.admin.service_client import AdminPeerClient, AdminPeerError

router = APIRouter(prefix="/admin/sourcing", tags=["admin-sourcing"])
_read = require_admin_permission(AdminPermission.SOURCING_READ)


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
