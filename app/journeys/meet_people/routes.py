from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import MEET_PEOPLE_RUN_PER_USER
from app.db.session import get_db
from app.journeys.meet_people import service
from app.pipelines.meet_people.schemas.meet import MeetGoalPeople, MeetPeopleRun

router = APIRouter(prefix="/api/goals/{goal_id}/meet-people", tags=["meet-people"])


@router.post(
    "/search",
    response_model=MeetPeopleRun,
    status_code=201,
    dependencies=[Depends(limit_by_user(MEET_PEOPLE_RUN_PER_USER))],
)
async def start_search(
    goal_id: UUID,
    find_more: bool = Query(
        default=False,
        description="Go on past the rounds the last search used, with its plan.",
    ),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetPeopleRun:
    return await service.start_run(db, user_id=user_id, goal_id=goal_id, find_more=find_more)


@router.get("/people", response_model=MeetGoalPeople)
async def get_goal_people(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetGoalPeople:
    return await service.get_goal_people(db, user_id=user_id, goal_id=goal_id)


@router.get("/search/latest", response_model=MeetPeopleRun)
async def get_latest_search(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetPeopleRun:
    return await service.get_latest_run(db, user_id=user_id, goal_id=goal_id)


@router.get("/search/{run_id}", response_model=MeetPeopleRun)
async def get_search(
    goal_id: UUID,
    run_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetPeopleRun:
    return await service.get_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
