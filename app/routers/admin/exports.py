from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.db.session import get_db
from app.schemas.admin.jobs import AdminJobStatus
from app.services.admin import job_access

router = APIRouter(prefix="/admin/exports", tags=["admin-exports"])
_export = require_admin_permission(AdminPermission.USERS_EXPORT)


@router.get("/{job_id}", response_model=AdminJobStatus)
async def export_status(
    job_id: UUID,
    _: AdminActor = Depends(_export),
    db: AsyncSession = Depends(get_db),
) -> AdminJobStatus:
    return await job_access.export_status(db, job_id=job_id)


@router.post("/{job_id}/download")
async def download_export(
    job_id: UUID,
    token: str = Query(min_length=20),
    _: AdminActor = Depends(_export),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Consume a one-time export only through an explicit user POST.

    Browsers and security scanners may speculatively GET links. Keeping the
    state-changing consumption off GET prevents them from burning the token.
    """
    export = await job_access.consume_export(db, job_id=job_id, token=token)
    return Response(
        content=export.content,
        media_type=job_access.PDF_CONTENT_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="{export.filename}"',
            "Cache-Control": "no-store, private",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )
