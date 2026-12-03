from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_job import AdminJob


def hash_download_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


async def create(
    db: AsyncSession,
    *,
    kind: str,
    user_id: UUID,
    requested_by: UUID,
    reason: str,
    note: str | None,
) -> AdminJob:
    job = AdminJob(kind=kind, user_id=user_id, requested_by=requested_by, reason=reason, note=note)
    db.add(job)
    await db.flush()
    return job


async def get(db: AsyncSession, job_id: UUID) -> AdminJob | None:
    return await db.get(AdminJob, job_id)


async def claim(db: AsyncSession, job_id: UUID, *, now: datetime | None = None) -> AdminJob | None:
    now = now or datetime.now(UTC)
    job = await db.scalar(select(AdminJob).where(AdminJob.id == job_id).with_for_update())
    if (
        job is None
        or job.status != "pending"
        or (job.next_attempt_at is not None and job.next_attempt_at > now)
    ):
        return None
    job.status = "running"
    job.started_at = now
    job.next_attempt_at = None
    job.attempt_count += 1
    await db.flush()
    return job


async def reclaim_stale(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    stale_after: timedelta = timedelta(minutes=10),
    max_attempts: int = 3,
) -> tuple[list[AdminJob], list[AdminJob]]:
    """Return abandoned jobs to pending, or fail them after bounded retries.

    A crashed worker can leave a job running after an idempotent Intelligence
    deletion and before the local delete commits. Row locking keeps concurrent
    maintenance jobs from reclaiming the same lifecycle job twice.
    """
    now = now or datetime.now(UTC)
    rows = list(
        (
            await db.scalars(
                select(AdminJob)
                .where(
                    AdminJob.status == "running",
                    AdminJob.started_at.is_not(None),
                    AdminJob.started_at <= now - stale_after,
                )
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    reclaimed: list[AdminJob] = []
    exhausted: list[AdminJob] = []
    for job in rows:
        if job.attempt_count >= max_attempts:
            job.status = "failed"
            job.error_code = "job_timeout"
            job.completed_at = now
            exhausted.append(job)
        else:
            job.status = "pending"
            job.started_at = None
            job.next_attempt_at = now
            reclaimed.append(job)
    await db.flush()
    return reclaimed, exhausted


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


async def clear_expired_exports(db: AsyncSession, *, now: datetime) -> None:
    await db.execute(
        update(AdminJob)
        .where(AdminJob.kind == "export", AdminJob.expires_at < now)
        .values(payload=None, download_token_hash=None)
    )
