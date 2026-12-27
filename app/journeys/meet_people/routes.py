from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import MEET_PEOPLE_RUN_PER_USER
from app.db.session import async_session_factory, get_db
from app.journeys.meet_people import routes_conversations, routes_goal, service
from app.pipelines.meet_people.schemas.meet import MeetGoalPeople, MeetPeopleRun, StopSearchIn
from app.pipelines.meet_people.services import live

router = APIRouter(prefix="/api/goals/{goal_id}/meet-people", tags=["meet-people"])
router.include_router(routes_conversations.router)
router.include_router(routes_goal.router)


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


@router.post("/search/{run_id}/stop", response_model=MeetPeopleRun)
async def stop_search(
    goal_id: UUID,
    run_id: UUID,
    body: StopSearchIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetPeopleRun:
    """Stops a running search, keeping or discarding what it found. It ends
    within a few seconds; the run's `stop` says it was asked."""
    return await service.stop_run(
        db, user_id=user_id, goal_id=goal_id, run_id=run_id, keep=body.keep
    )


@router.get(
    "/search/{run_id}/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def stream_search(
    goal_id: UUID, run_id: UUID, user_id: UUID = Depends(require_user_id)
) -> StreamingResponse:
    """The run as server-sent events, each time it changed, until it ends."""

    async def read() -> MeetPeopleRun:
        # A session for each read, so an open stream holds no connection.
        async with async_session_factory() as db:
            return await service.get_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)

    # Read before the response starts, so a wrong goal or run is still a 404.
    first = await read()
    return StreamingResponse(
        live.follow(first, read),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/search/{run_id}", response_model=MeetPeopleRun)
async def get_search(
    goal_id: UUID,
    run_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetPeopleRun:
    return await service.get_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
