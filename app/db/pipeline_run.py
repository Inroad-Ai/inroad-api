"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep

_ACTIVE_STATUSES = ("pending", "running")


async def list_active_runs(
    db: AsyncSession, *, user_id: UUID, kind: str, params: dict[str, Any] | None = None
) -> list[PipelineRun]:
    """Pending or running runs for this user+kind, newest first. `params`
    narrows by containment, so {"person_id": ...} matches every sequence
    position for that person."""
    statement = select(PipelineRun).where(
        PipelineRun.user_id == user_id,
        PipelineRun.kind == kind,
        PipelineRun.status.in_(_ACTIVE_STATUSES),
    )
    if params is not None:
        statement = statement.where(PipelineRun.params.contains(params))
    result = await db.execute(statement.order_by(PipelineRun.created_at.desc()))
    return list(result.scalars().all())


async def find_active_run(
    db: AsyncSession, *, user_id: UUID, kind: str, params: dict[str, Any] | None = None
) -> PipelineRun | None:
    """Checked before enqueueing, so a second click gets the run already in
    flight instead of a second one."""
    runs = await list_active_runs(db, user_id=user_id, kind=kind, params=params)
    return runs[0] if runs else None


async def create_pipeline_run(
    db: AsyncSession, *, user_id: UUID, kind: str, params: dict[str, Any] | None = None
) -> PipelineRun:
    run = PipelineRun(user_id=user_id, kind=kind, params=params)
    db.add(run)
    await db.commit()
    await db.refresh(run)
    return run


async def get_pipeline_run(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> PipelineRun | None:
    """None whether the row is missing or someone else's: a guessed id must
    not confirm another user's run exists."""
    result = await db.execute(
        select(PipelineRun).where(PipelineRun.id == run_id, PipelineRun.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def get_latest_run(db: AsyncSession, *, user_id: UUID, kind: str) -> PipelineRun | None:
    result = await db.execute(
        select(PipelineRun)
        .where(PipelineRun.user_id == user_id, PipelineRun.kind == kind)
        .order_by(PipelineRun.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def list_runs(db: AsyncSession, *, user_id: UUID, kind: str, limit: int) -> list[PipelineRun]:
    """The caller's runs of this kind, newest first."""
    result = await db.execute(
        select(PipelineRun)
        .where(PipelineRun.user_id == user_id, PipelineRun.kind == kind)
        .order_by(PipelineRun.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def latest_run_id_with_matches(
    db: AsyncSession, *, user_id: UUID, kind: str, excluding: UUID
) -> UUID | None:
    """The newest run of this kind, other than `excluding`, whose save_matches
    step saved at least one company."""
    result = await db.execute(
        select(PipelineRun.id)
        .join(PipelineStep, PipelineStep.pipeline_run_id == PipelineRun.id)
        .where(
            PipelineRun.user_id == user_id,
            PipelineRun.kind == kind,
            PipelineRun.id != excluding,
            PipelineStep.step_name == "save_matches",
            PipelineStep.status == "succeeded",
            func.jsonb_array_length(PipelineStep.output["saved_company_ids"]) > 0,
        )
        .order_by(PipelineRun.created_at.desc())
        .limit(1)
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
        .values(status="running", started_at=datetime.now(UTC))
    )
    await db.commit()
    return result.rowcount > 0


async def mark_finished(
    db: AsyncSession,
    *,
    run_id: UUID,
    status: str,
    error: str | None = None,
    error_code: str | None = None,
) -> None:
    await db.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run_id)
        .values(status=status, error=error, error_code=error_code, finished_at=datetime.now(UTC))
    )
    await db.commit()


async def mark_claimed_finished(
    db: AsyncSession,
    *,
    run_id: UUID,
    status: str,
    error: str | None = None,
    error_code: str | None = None,
) -> bool:
    """Finish only a run the worker still owns.

    An administrator can cancel a running pipeline run.  The cancellation
    changes its status before the arq task has necessarily unwound, so a
    late worker completion must not overwrite ``cancelled_by_admin``.
    """
    result = await db.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run_id, PipelineRun.status == "running")
        .values(status=status, error=error, error_code=error_code, finished_at=datetime.now(UTC))
    )
    await db.commit()
    return bool(result.rowcount)


async def cancel_run(db: AsyncSession, *, run_id: UUID) -> PipelineRun | None:
    result = await db.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run_id, PipelineRun.status.in_(_ACTIVE_STATUSES))
        .values(
            status="failed",
            error="This run was cancelled by an administrator.",
            error_code="cancelled_by_admin",
            finished_at=datetime.now(UTC),
        )
        .returning(PipelineRun)
    )
    row = result.scalar_one_or_none()
    return row


async def fail_stale_runs(
    db: AsyncSession, *, kind: str, older_than: datetime, error: str, error_code: str
) -> int:
    """Fails every pending or running run of this kind last touched before
    `older_than`. Deliberately across all users: a maintenance sweep that only
    ever moves a run to failed, never reads one back."""
    result = await db.execute(
        update(PipelineRun)
        .where(
            PipelineRun.kind == kind,
            PipelineRun.status.in_(_ACTIVE_STATUSES),
            func.coalesce(PipelineRun.started_at, PipelineRun.created_at) < older_than,
        )
        .values(status="failed", error=error, error_code=error_code, finished_at=datetime.now(UTC))
    )
    await db.commit()
    return result.rowcount
