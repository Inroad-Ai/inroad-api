from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission
from app.core.admin_permissions import AdminPermission
from app.core.errors import AppError
from app.db.admin import jobs as jobs_db
from app.db.session import get_db
from app.schemas.admin.jobs import AdminJobStatus
from app.services.admin.jobs import download_token

router = APIRouter(prefix="/admin/exports", tags=["admin-exports"])
_export = require_admin_permission(AdminPermission.USERS_EXPORT)


@router.get("/{job_id}", response_model=AdminJobStatus)
async def export_status_or_download(
    job_id: UUID,
    token: str | None = Query(default=None, min_length=20),
    _: AdminActor = Depends(_export),
    db: AsyncSession = Depends(get_db),
):
    job = await jobs_db.get(db, job_id)
    if job is None or job.kind != "export":
        raise AppError("admin_export_not_found", "Export was not found.", status_code=404)
    if token is None:
        url = None
        if (
            job.status == "succeeded"
            and job.downloaded_at is None
            and job.expires_at is not None
            and job.expires_at > datetime.now(UTC)
        ):
            url = f"/admin/exports/{job.id}?token={download_token(job)}"
        return AdminJobStatus(
            job_id=job.id,
            kind=job.kind,
            status=job.status,
            error_code=job.error_code,
            expires_at=job.expires_at,
            download_url=url,
        )
    consumed = await jobs_db.consume_export(db, job_id=job_id, token=token)
    if consumed is None:
        raise AppError(
            "admin_export_unavailable", "Export link is expired or already used.", status_code=410
        )
    payload = consumed.payload or {}
    consumed.payload = None
    consumed.download_token_hash = None
    await db.commit()
    return JSONResponse(
        content=json.loads(
            json.dumps(
                payload,
                default=lambda value: (
                    value.isoformat() if isinstance(value, datetime) else str(value)
                ),
            )
        ),
        headers={
            "Content-Disposition": f'attachment; filename="inroad-user-{job.user_id}.json"',
            "Cache-Control": "no-store, private",
            "Pragma": "no-cache",
        },
    )
