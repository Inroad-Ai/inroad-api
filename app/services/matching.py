"""Business logic for the company-match run: starting one (reusing an
active run rather than queueing a second for the same click) and reading
one back with its result."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.models.pipeline_run import PipelineRun
from app.schemas.pipeline import MatchRunResult

_KIND = "company_match"
_RUN_NOT_FOUND = AppError("match_run_not_found", "Match run not found", status_code=404)


async def start_match_run(db: AsyncSession, *, user_id: UUID) -> PipelineRun:
    """A second click while a run is still pending/running gets back that
    same run rather than queueing a duplicate."""
    active = await pipeline_run_db.find_active_run(db, user_id=user_id, kind=_KIND)
    if active is not None:
        return active

    run = await pipeline_run_db.create_pipeline_run(db, user_id=user_id, kind=_KIND)
    await get_arq_pool().enqueue_job("match_companies", str(run.id), str(user_id))
    return run


async def get_match_run(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> MatchRunResult:
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None:
        raise _RUN_NOT_FOUND

    matched_company_ids: list[UUID] = []
    if run.status == "completed":
        step = await pipeline_step_db.get_latest_step(
            db, pipeline_run_id=run.id, step_name="save_matches"
        )
        if step is not None and step.output:
            matched_company_ids = [
                UUID(company_id) for company_id in step.output.get("saved_company_ids", [])
            ]

    return MatchRunResult(
        id=run.id,
        status=run.status,
        error=run.error,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        matched_company_ids=matched_company_ids,
    )
