from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.goals import runs as goal_runs
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.core.errors import FounderRunNotFound
from app.pipelines.founder_customers.db import founder_results as founder_results_db
from app.pipelines.founder_customers.schemas.founder import (
    FounderProfile,
    FounderResultBody,
    FounderRun,
    FounderRunProduct,
)
from app.pipelines.founder_customers.services import founder_progress

logger = logging.getLogger(__name__)

KIND = "founder_customers"


async def start_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, profile: FounderProfile
) -> PipelineRun:
    """One search per product at a time: a second start returns the run in
    flight, even if the product was edited since. The run keeps its own copy of
    the product, so a later edit never changes what a search was for."""
    subject = str(product_id)
    active = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=goal_id, kind=KIND, subject=subject
    )
    if active is not None:
        return active
    return await goal_runs.start_goal_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=KIND,
        params={"profile": profile.model_dump(mode="json")},
        subject=subject,
    )


def _profile_of(run: PipelineRun) -> FounderProfile:
    return FounderProfile.model_validate((run.params or {})["profile"])


async def load_profile(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> FounderProfile:
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None or run.kind != KIND:
        raise FounderRunNotFound()
    return _profile_of(run)


async def read_run(db: AsyncSession, *, user_id: UUID, run: PipelineRun) -> FounderRun:
    if run.kind != KIND:
        raise FounderRunNotFound()
    stored = await founder_results_db.get_founder_result(
        db, user_id=user_id, pipeline_run_id=run.id
    )
    result = FounderResultBody.model_validate(stored) if stored is not None else FounderResultBody()
    progress: list[dict[str, Any]] = []
    if run.status in ("pending", "running"):
        try:
            progress = await founder_progress.load(run.id)
        except Exception:  # noqa: BLE001 - progress is a view; the run reads without it
            logger.warning("founder search progress not readable", exc_info=True)
    return FounderRun(
        **result.model_dump(),
        run_id=run.id,
        status=run.status,
        error=run.error,
        error_code=run.error_code,
        created_at=run.created_at,
        finished_at=run.finished_at,
        product=FounderRunProduct(name=_profile_of(run).product.name),
        progress=progress,
    )


async def save_result(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, result: FounderResultBody
) -> None:
    await founder_results_db.save_founder_result(
        db, user_id=user_id, pipeline_run_id=run_id, result=result.model_dump(mode="json")
    )
