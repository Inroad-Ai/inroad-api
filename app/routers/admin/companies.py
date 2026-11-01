from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.core.errors import AppError
from app.core.settings import settings
from app.db.session import get_db
from app.schemas.admin.phase3 import AdminGlobalCompanyDetail, AdminGlobalCompanyPage
from app.services.admin import companies
from app.services.admin.service_client import AdminPeerClient, AdminPeerError

router = APIRouter(prefix="/admin/companies", tags=["admin-companies"])
_read = require_admin_permission(AdminPermission.COMPANIES_READ)


@router.get("", response_model=AdminGlobalCompanyPage)
async def list_companies(
    request: Request,
    q: str | None = Query(None, max_length=253),
    cursor: str | None = None,
    limit: int = Query(25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminGlobalCompanyPage:
    return await companies.list_companies(
        db,
        actor=actor,
        request_id=getattr(request.state, "request_id", None),
        query=q,
        cursor=cursor,
        limit=limit,
    )


@router.get("/{domain}", response_model=AdminGlobalCompanyDetail)
async def company_detail(
    domain: str,
    request: Request,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminGlobalCompanyDetail:
    detail = await companies.local_detail(
        db, actor=actor, request_id=getattr(request.state, "request_id", None), domain=domain
    )
    if detail is None:
        raise AppError("admin_company_not_found", "Company was not found", status_code=404)
    try:
        detail.sourcing = await AdminPeerClient(
            base_url=settings.sourcing_base_url, audience="inroad-sourcing"
        ).request("GET", f"/internal/admin/companies/{domain}", scope="admin:read")
    except AdminPeerError:
        detail.sourcing = None
    return detail
