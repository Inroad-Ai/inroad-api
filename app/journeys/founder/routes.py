from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_RUN_PER_USER
from app.db.session import get_db
from app.journeys.founder import service
from app.pipelines.founder_customers.schemas.founder import FounderRun
from app.schemas.pipeline import PipelineRunOut

router = APIRouter(prefix="/api/goals/{goal_id}/founder", tags=["founder"])


@router.post(
    "/customers",
    response_model=PipelineRunOut,
    status_code=201,
    dependencies=[Depends(limit_by_user(FOUNDER_RUN_PER_USER))],
)
async def start_search(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    run = await service.start_run(db, user_id=user_id, goal_id=goal_id)
    return PipelineRunOut.model_validate(run)


@router.get("/customers/latest", response_model=FounderRun)
async def get_latest_search(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderRun:
    return await service.get_latest_run(db, user_id=user_id, goal_id=goal_id)


@router.get("/customers/{run_id}", response_model=FounderRun)
async def get_search(
    goal_id: UUID,
    run_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderRun:
    return await service.get_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
