from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.goals import runs as goal_runs
from app.goals import service as goals_service
from app.journeys.founder.schemas import FounderIntent
from app.models.goal import Goal
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.core.errors import FounderProductIncomplete
from app.pipelines.founder_customers.schemas.founder import FounderRun
from app.pipelines.founder_customers.schemas.product_read import ProductReadRun
from app.pipelines.founder_customers.services import founder_runs, product_reads

JOURNEY = "founder"


async def _founder_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Goal:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != JOURNEY:
        raise AppError("goal_not_found", "Goal not found", status_code=404)
    return goal


async def start_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> PipelineRun:
    """Searches for the product saved on the goal."""
    goal = await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    intent = FounderIntent.model_validate(goal.intent)
    missing = intent.missing()
    if missing:
        raise FounderProductIncomplete(missing)
    return await founder_runs.start_run(
        db, user_id=user_id, goal_id=goal.id, profile=intent.to_profile()
    )


async def get_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID) -> FounderRun:
    await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    run = await goal_runs.get_goal_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    return await founder_runs.read_run(db, user_id=user_id, run=run)


async def get_latest_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderRun:
    await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    run = await goal_runs.get_latest_goal_run(
        db, user_id=user_id, goal_id=goal_id, kind=founder_runs.KIND
    )
    return await founder_runs.read_run(db, user_id=user_id, run=run)


async def start_product_read(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, website: str
) -> PipelineRun:
    """Reads the founder's own website to suggest the Your product rows."""
    goal = await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    return await product_reads.start_read(db, user_id=user_id, goal_id=goal.id, website=website)


async def get_latest_product_read(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> ProductReadRun:
    await _founder_goal(db, user_id=user_id, goal_id=goal_id)
    run = await goal_runs.get_latest_goal_run(
        db, user_id=user_id, goal_id=goal_id, kind=product_reads.KIND
    )
    return await product_reads.read_run(db, user_id=user_id, run=run)
