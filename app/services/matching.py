"""Business logic for the company-match run: starting one (reusing an
active run rather than queueing a second for the same click) and reading
one back with its result."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.schemas.pipeline import MatchRunResult
from app.services import pipeline_runs as pipeline_runs_service

_KIND = "company_match"
_RUN_NOT_FOUND = AppError("match_run_not_found", "Match run not found", status_code=404)


async def start_match_run(db: AsyncSession, *, user_id: UUID) -> PipelineRun:
    """A second click while a run is still pending/running gets back that
    same run rather than queueing a duplicate."""
    return await pipeline_runs_service.start_run(
        db, user_id=user_id, kind=_KIND, job_name="match_companies", job_args=(str(user_id),)
    )


async def get_match_run(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> MatchRunResult:
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None:
        raise _RUN_NOT_FOUND
    return await _result(db, run)


async def get_latest_match_run(db: AsyncSession, *, user_id: UUID) -> MatchRunResult:
    """The caller's most recent match run, so a page can follow one it did
    not start (the dashboard after onboarding)."""
    run = await pipeline_run_db.get_latest_run(db, user_id=user_id, kind=_KIND)
    if run is None:
        raise _RUN_NOT_FOUND
    return await _result(db, run)


async def _result(db: AsyncSession, run: PipelineRun) -> MatchRunResult:
    """Matches appear once save_matches has finished, before their research;
    each research step that saved its company adds to the researched list."""
    steps = await pipeline_step_db.list_steps(db, pipeline_run_id=run.id)
    matched: list[UUID] = []
    researched: list[UUID] = []
    for step in steps:
        if step.status != "succeeded" or not step.output:
            continue
        if step.step_name == "save_matches":
            matched = [UUID(i) for i in step.output.get("saved_company_ids", [])]
        elif step.step_name == "research_candidate":
            researched += [UUID(i) for i in step.output.get("researched_company_ids", [])]
    return MatchRunResult.model_validate(run).model_copy(
        update={"matched_company_ids": matched, "researched_company_ids": researched}
    )


async def start_pipeline_step(
    db: AsyncSession, *, pipeline_run_id: UUID, step_name: str
) -> PipelineStep:
    """Pipeline nodes call this instead of app/db/pipeline_step.py directly -
    services/ is the boundary, pipelines/ never touches Postgres itself."""
    return await pipeline_step_db.start_step(
        db, pipeline_run_id=pipeline_run_id, step_name=step_name
    )


async def finish_pipeline_step(
    db: AsyncSession,
    *,
    step_id: UUID,
    status: str,
    output: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    await pipeline_step_db.finish_step(
        db, step_id=step_id, status=status, output=output, error=error
    )


async def list_existing_company_domains(db: AsyncSession, *, user_id: UUID) -> set[str]:
    return await companies_db.list_domains(db, user_id=user_id)
