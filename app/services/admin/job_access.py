"""Status and one-time download reads for queued admin jobs."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db.admin import jobs as jobs_db
from app.models.admin_job import AdminJob
from app.schemas.admin.jobs import AdminJobStatus
from app.services.admin.jobs import download_token

PDF_CONTENT_TYPE = "application/pdf"
_EXPORT_NOT_FOUND = AppError("admin_export_not_found", "Export was not found.", status_code=404)
_DELETION_NOT_FOUND = AppError(
    "admin_deletion_not_found", "Deletion was not found.", status_code=404
)
_EXPORT_INVALID = AppError(
    "admin_export_invalid", "The export artifact is unavailable.", status_code=410
)


@dataclass(frozen=True)
class ExportFile:
    content: bytes
    filename: str


async def _job_of_kind(db: AsyncSession, job_id: UUID, kind: str, missing: AppError) -> AdminJob:
    job = await jobs_db.get(db, job_id)
    if job is None or job.kind != kind:
        raise missing
    return job


async def export_status(db: AsyncSession, *, job_id: UUID) -> AdminJobStatus:
    job = await _job_of_kind(db, job_id, "export", _EXPORT_NOT_FOUND)
    is_downloadable = (
        job.status == "succeeded"
        and job.downloaded_at is None
        and job.expires_at is not None
        and job.expires_at > datetime.now(UTC)
    )
    return AdminJobStatus(
        job_id=job.id,
        kind=job.kind,
        status=job.status,
        error_code=job.error_code,
        expires_at=job.expires_at,
        download_url=(
            f"/admin/exports/{job.id}/download?token={download_token(job)}"
            if is_downloadable
            else None
        ),
    )


async def consume_export(db: AsyncSession, *, job_id: UUID, token: str) -> ExportFile:
    """Return the export once and erase its stored content."""
    await _job_of_kind(db, job_id, "export", _EXPORT_NOT_FOUND)
    consumed = await jobs_db.consume_export(db, job_id=job_id, token=token)
    if consumed is None:
        raise AppError(
            "admin_export_unavailable", "Export link is expired or already used.", status_code=410
        )
    artifact = consumed.payload or {}
    if artifact.get("content_type") != PDF_CONTENT_TYPE or not artifact.get("content_base64"):
        raise _EXPORT_INVALID
    try:
        content = base64.b64decode(artifact["content_base64"], validate=True)
    except (ValueError, TypeError):
        raise _EXPORT_INVALID from None
    consumed.payload = None
    consumed.download_token_hash = None
    await db.commit()
    return ExportFile(content=content, filename=artifact.get("filename", "inroad-export.pdf"))


async def deletion_status(db: AsyncSession, *, job_id: UUID) -> AdminJobStatus:
    job = await _job_of_kind(db, job_id, "delete", _DELETION_NOT_FOUND)
    return AdminJobStatus(
        job_id=job.id, kind=job.kind, status=job.status, error_code=job.error_code
    )
