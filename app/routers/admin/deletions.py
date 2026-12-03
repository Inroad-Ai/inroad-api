from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.db.session import get_db
from app.schemas.admin.jobs import AdminJobStatus
from app.services.admin import job_access

router = APIRouter(prefix="/admin/deletions", tags=["admin-deletions"])
_delete = require_admin_permission(AdminPermission.USERS_DELETE)


@router.get("/{job_id}", response_model=AdminJobStatus)
async def deletion_status(
    job_id: UUID,
    _: AdminActor = Depends(_delete),
    db: AsyncSession = Depends(get_db),
) -> AdminJobStatus:
    return await job_access.deletion_status(db, job_id=job_id)
