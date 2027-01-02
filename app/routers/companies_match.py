"""The match endpoints without a goal in the path: they act on the job search
selected in the app, else the person's default one. The goal-scoped copies live
under the job_seeker journey."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import MATCH_PER_USER
from app.db.session import get_db
from app.journeys.job_seeker.scope import current_goal_id, current_job_search
from app.schemas.pipeline import MatchRunListResponse, MatchRunResult, MatchStartIn, PipelineRunOut
from app.services import matching as matching_service
from app.services import profile as profile_service

router = APIRouter(prefix="/api/companies", tags=["companies"])


@router.post(
    "/match",
    response_model=PipelineRunOut,
    status_code=201,
    dependencies=[Depends(limit_by_user(MATCH_PER_USER))],
)
async def start_match(
    request: Request,
    body: MatchStartIn | None = None,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    """No domain: this searches for companies matching the caller's own
    profile instead. Pre-checks a profile exists so a caller who hasn't
    finished onboarding gets a clear 404 instead of a job that will just
    fail once picked up."""
    await profile_service.get_profile(db, user_id=user_id)
    goal_id = await current_goal_id(request, user_id, db)
    run = await matching_service.start_match_run(
        db, user_id=user_id, goal_id=goal_id, widen=body.widen if body else None
    )
    return PipelineRunOut.model_validate(run)


@router.get("/match", response_model=MatchRunListResponse)
async def list_matches(
    request: Request,
    limit: int = Query(default=20, ge=1, le=50),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MatchRunListResponse:
    """The caller's match runs, newest first, each in the shape of
    GET /match/{run_id}. Empty list when they have never run one."""
    goal_id = await current_job_search(request, user_id, db)
    if goal_id is None:
        return MatchRunListResponse(items=[])
    return await matching_service.list_match_runs(db, user_id=user_id, goal_id=goal_id, limit=limit)


@router.get("/match/latest", response_model=MatchRunResult)
async def get_latest_match(
    request: Request,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MatchRunResult:
    """The caller's most recent match run: its saved matches and how many
    are researched. When that run failed or saved nothing, `last_with_matches`
    is the id of the latest earlier run that saved matches (fetch it with
    GET /match/{run_id}). 404 when they have never run one."""
    goal_id = await current_job_search(request, user_id, db)
    if goal_id is None:
        raise AppError("match_run_not_found", "Match run not found", status_code=404)
    return await matching_service.get_latest_match_run(db, user_id=user_id, goal_id=goal_id)


@router.get("/match/{run_id}", response_model=MatchRunResult)
async def get_match(
    run_id: UUID,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MatchRunResult:
    return await matching_service.get_match_run(db, user_id=user_id, run_id=run_id, goal_id=goal_id)


@router.post("/match/{run_id}/stop", response_model=MatchRunResult)
async def stop_match(
    run_id: UUID,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MatchRunResult:
    """Ends the search and keeps the jobs it has found so far."""
    return await matching_service.stop_match_run(
        db, user_id=user_id, run_id=run_id, goal_id=goal_id
    )
