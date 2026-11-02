from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_job import AdminJob


def hash_download_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


async def get(db: AsyncSession, job_id: UUID) -> AdminJob | None:
    return await db.get(AdminJob, job_id)


async def claim(db: AsyncSession, job_id: UUID) -> AdminJob | None:
    job = await db.scalar(select(AdminJob).where(AdminJob.id == job_id).with_for_update())
    if job is None or job.status != "pending":
        return None
    job.status = "running"
    job.started_at = datetime.now(UTC)
    await db.flush()
    return job


async def consume_export(db: AsyncSession, *, job_id: UUID, token: str) -> AdminJob | None:
    now = datetime.now(UTC)
    job = await db.scalar(
        select(AdminJob)
        .where(
            AdminJob.id == job_id,
            AdminJob.kind == "export",
            AdminJob.status == "succeeded",
            AdminJob.download_token_hash == hash_download_token(token),
            AdminJob.downloaded_at.is_(None),
            AdminJob.expires_at > now,
        )
        .with_for_update()
    )
    if job is None:
        return None
    job.downloaded_at = now
    await db.flush()
    return job
