from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.core.errors import AppError
from app.db.admin import jobs as jobs_db
from app.db.session import get_db
from app.schemas.admin.jobs import AdminJobStatus

router = APIRouter(prefix="/admin/deletions", tags=["admin-deletions"])
_delete = require_admin_permission(AdminPermission.USERS_DELETE)


@router.get("/{job_id}", response_model=AdminJobStatus)
async def deletion_status(
    job_id: UUID,
    _: AdminActor = Depends(_delete),
    db: AsyncSession = Depends(get_db),
) -> AdminJobStatus:
    job = await jobs_db.get(db, job_id)
    if job is None or job.kind != "delete":
        raise AppError("admin_deletion_not_found", "Deletion was not found.", status_code=404)
    return AdminJobStatus(
        job_id=job.id,
        kind=job.kind,
        status=job.status,
        error_code=job.error_code,
        expires_at=None,
        download_url=None,
    )
