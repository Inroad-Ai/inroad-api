"""Steps belong to a run the caller already holds a user_id-scoped
reference to (see db/pipeline_run.py), so these take a bare pipeline_run_id
rather than re-checking ownership on every write."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pipeline_step import PipelineStep


async def start_step(
    db: AsyncSession,
    *,
    pipeline_run_id: UUID,
    step_name: str,
    input: dict[str, Any] | None = None,
) -> PipelineStep:
    step = PipelineStep(
        pipeline_run_id=pipeline_run_id, step_name=step_name, status="started", input=input
    )
    db.add(step)
    await db.commit()
    await db.refresh(step)
    return step


async def get_latest_step(
    db: AsyncSession, *, pipeline_run_id: UUID, step_name: str
) -> PipelineStep | None:
    """Most recent row for this step name - there's only ever one in the
    current graph, but "latest" is the correct read either way."""
    result = await db.execute(
        select(PipelineStep)
        .where(
            PipelineStep.pipeline_run_id == pipeline_run_id,
            PipelineStep.step_name == step_name,
        )
        .order_by(PipelineStep.started_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def list_steps(db: AsyncSession, *, pipeline_run_id: UUID) -> list[PipelineStep]:
    result = await db.execute(
        select(PipelineStep)
        .where(PipelineStep.pipeline_run_id == pipeline_run_id)
        .order_by(PipelineStep.started_at)
    )
    return list(result.scalars().all())


async def finish_step(
    db: AsyncSession,
    *,
    step_id: UUID,
    status: str,
    output: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    await db.execute(
        update(PipelineStep)
        .where(PipelineStep.id == step_id)
        .values(status=status, output=output, error=error, finished_at=datetime.now(UTC))
    )
    await db.commit()
