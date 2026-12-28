from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import MATCH_PER_USER
from app.db.session import get_db
from app.goals import service as goals_service
from app.journeys.job_seeker.readiness_routes import router as readiness_router
from app.journeys.job_seeker.scope import current_goal_id
from app.schemas.match_rating import LearningOut
from app.schemas.pipeline import MatchRunListResponse, MatchRunResult, MatchStartIn, PipelineRunOut
from app.services import match_ratings as match_ratings_service
from app.services import matching as matching_service

router = APIRouter(prefix="/api/goals/{goal_id}/job-seeker", tags=["job-seeker"])
router.include_router(readiness_router)


@router.post(
    "/match",
    response_model=PipelineRunOut,
    status_code=201,
    dependencies=[Depends(limit_by_user(MATCH_PER_USER))],
)
async def start_match(
    goal_id: UUID,
    body: MatchStartIn | None = None,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    run = await matching_service.start_match_run(
        db, user_id=user_id, goal_id=goal_id, widen=body.widen if body else None
    )
    return PipelineRunOut.model_validate(run)


@router.get("/match", response_model=MatchRunListResponse)
async def list_matches(
    goal_id: UUID,
    limit: int = Query(default=20, ge=1, le=50),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MatchRunListResponse:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    return await matching_service.list_match_runs(db, user_id=user_id, goal_id=goal_id, limit=limit)


@router.get("/match/latest", response_model=MatchRunResult)
async def get_latest_match(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MatchRunResult:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    return await matching_service.get_latest_match_run(db, user_id=user_id, goal_id=goal_id)


@router.get("/match/{run_id}", response_model=MatchRunResult)
async def get_match(
    goal_id: UUID,
    run_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MatchRunResult:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    return await matching_service.get_match_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)


@router.get("/ratings/learning", response_model=LearningOut)
async def get_learning(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> LearningOut:
    return await match_ratings_service.learning(db, user_id=user_id, goal_id=goal_id)


@router.delete("/ratings/learning", response_model=LearningOut)
async def reset_learning(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> LearningOut:
    """Forgets this goal's ratings, here and in inroad-intelligence."""
    return await match_ratings_service.reset(db, user_id=user_id, goal_id=goal_id)
