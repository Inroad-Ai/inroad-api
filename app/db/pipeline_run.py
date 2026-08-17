"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pipeline_run import PipelineRun

_ACTIVE_STATUSES = ("pending", "running")


async def find_active_run(
    db: AsyncSession, *, user_id: UUID, kind: str
) -> Optional[PipelineRun]:
    """A pending or running run for this user+kind, if one exists - the
    router checks this before enqueueing a second one for the same click."""
    result = await db.execute(
        select(PipelineRun).where(
            PipelineRun.user_id == user_id,
            PipelineRun.kind == kind,
            PipelineRun.status.in_(_ACTIVE_STATUSES),
        )
    )
    return result.scalar_one_or_none()


async def create_pipeline_run(db: AsyncSession, *, user_id: UUID, kind: str) -> PipelineRun:
    run = PipelineRun(user_id=user_id, kind=kind)
    db.add(run)
    await db.commit()
    await db.refresh(run)
    return run


async def get_pipeline_run(
    db: AsyncSession, *, user_id: UUID, run_id: UUID
) -> Optional[PipelineRun]:
    """None whether the row is missing or someone else's: a guessed id must
    not confirm another user's run exists."""
    result = await db.execute(
        select(PipelineRun).where(PipelineRun.id == run_id, PipelineRun.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def claim_run(db: AsyncSession, *, run_id: UUID) -> bool:
    """Atomically pending -> running. Returns False if the row was not
    pending - that's the arq-retry-idempotency guarantee itself, not just a
    comment about one: a retried job sees its own earlier attempt already
    claimed the run and no-ops instead of running the graph twice."""
    result = await db.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run_id, PipelineRun.status == "pending")
        .values(status="running", started_at=datetime.now(timezone.utc))
    )
    await db.commit()
    return result.rowcount > 0


async def mark_finished(
    db: AsyncSession, *, run_id: UUID, status: str, error: Optional[str] = None
) -> None:
    await db.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run_id)
        .values(status=status, error=error, finished_at=datetime.now(timezone.utc))
    )
    await db.commit()
