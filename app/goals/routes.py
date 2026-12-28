from __future__ import annotations

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import MATCH_PER_USER
from app.db.session import get_db
from app.goals import runs, service
from app.goals.schemas import (
    GoalCreate,
    GoalListOut,
    GoalOrder,
    GoalOut,
    GoalUpdate,
    RunCreate,
)
from app.schemas.agents import ResearchOut, ResearchStart
from app.schemas.meet_report import MeetReport
from app.schemas.pipeline import PipelineRunOut
from app.schemas.work import WorkHistoryOut, WorkKind, WorkOut
from app.services import goal_research, goal_work, meet_report, work_history

router = APIRouter(prefix="/api/goals", tags=["goals"])


@router.get("", response_model=GoalListOut)
async def list_goals(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> GoalListOut:
    return await service.list_goals(db, user_id=user_id)


@router.post("", response_model=GoalOut, status_code=status.HTTP_201_CREATED)
async def create_goal(
    body: GoalCreate, user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> GoalOut:
    goal = await service.create_goal(db, user_id=user_id, body=body)
    # Built first: a lost start race rolls back and expires the goal.
    created = GoalOut.model_validate(goal)
    await runs.start_first_search(db, user_id=user_id, goal=goal)
    await goal_research.start_on_create(user_id=user_id, goal=created)
    return created


@router.post("/order", response_model=GoalListOut)
async def reorder_goals(
    body: GoalOrder, user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> GoalListOut:
    return await service.reorder_goals(db, user_id=user_id, body=body)


@router.get("/{goal_id}", response_model=GoalOut)
async def get_goal(
    goal_id: UUID, user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> GoalOut:
    return GoalOut.model_validate(await service.get_goal(db, user_id=user_id, goal_id=goal_id))


@router.patch("/{goal_id}", response_model=GoalOut)
async def update_goal(
    goal_id: UUID,
    body: GoalUpdate,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> GoalOut:
    return GoalOut.model_validate(
        await runs.edit_goal(db, user_id=user_id, goal_id=goal_id, body=body)
    )


@router.post("/{goal_id}/pause", response_model=GoalOut)
async def pause_goal(
    goal_id: UUID, user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> GoalOut:
    return GoalOut.model_validate(await service.pause_goal(db, user_id=user_id, goal_id=goal_id))


@router.post("/{goal_id}/resume", response_model=GoalOut)
async def resume_goal(
    goal_id: UUID, user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> GoalOut:
    return GoalOut.model_validate(await service.resume_goal(db, user_id=user_id, goal_id=goal_id))


@router.post("/{goal_id}/done", response_model=GoalOut)
async def finish_goal(
    goal_id: UUID, user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> GoalOut:
    return GoalOut.model_validate(await service.finish_goal(db, user_id=user_id, goal_id=goal_id))


@router.delete("/{goal_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_goal(
    goal_id: UUID, user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> None:
    await service.delete_goal(db, user_id=user_id, goal_id=goal_id)


@router.post(
    "/{goal_id}/runs",
    response_model=PipelineRunOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_by_user(MATCH_PER_USER))],
)
async def start_run(
    goal_id: UUID,
    body: RunCreate,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    run = await runs.start_requested_run(db, user_id=user_id, goal_id=goal_id, kind=body.kind)
    return PipelineRunOut.model_validate(run)


@router.get("/{goal_id}/work", response_model=WorkOut)
async def goal_work_overview(
    goal_id: UUID, user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> WorkOut:
    """Everything this goal has running, and the last five things it finished."""
    return await goal_work.read(db, user_id=user_id, goal_id=goal_id)


@router.get("/{goal_id}/work/history", response_model=WorkHistoryOut)
async def goal_work_history(
    goal_id: UUID,
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    # Minutes ahead of UTC, so a day is the caller's own.
    utc_offset: Annotated[int, Query(ge=-840, le=840)] = 0,
    q: Annotated[str, Query(max_length=100)] = "",
    kind: WorkKind | None = None,
    # Only what ended on these days, both included, in the caller's own time.
    from_day: date | None = None,
    to_day: date | None = None,
    outcome: Literal["completed", "failed"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> WorkHistoryOut:
    """What this goal's searches did over a period: each run that ended, and the totals."""
    return await work_history.read(
        db,
        user_id=user_id,
        goal_id=goal_id,
        days=days,
        utc_offset=utc_offset,
        q=q,
        kind=kind,
        status=outcome,
        from_day=from_day,
        to_day=to_day,
        limit=limit,
        offset=offset,
    )


@router.get("/{goal_id}/runs/latest", response_model=PipelineRunOut)
async def latest_run(
    goal_id: UUID,
    kind: str,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    run = await runs.get_latest_goal_run(db, user_id=user_id, goal_id=goal_id, kind=kind)
    return PipelineRunOut.model_validate(run)


@router.get("/{goal_id}/runs/{run_id}", response_model=PipelineRunOut)
async def get_run(
    goal_id: UUID,
    run_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    run = await runs.get_goal_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    return PipelineRunOut.model_validate(run)


@router.get("/{goal_id}/research", response_model=ResearchOut)
async def goal_research_overview(
    goal_id: UUID, user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> ResearchOut:
    return await goal_research.overview(db, user_id=user_id, goal_id=goal_id)


@router.post("/{goal_id}/research", status_code=status.HTTP_202_ACCEPTED)
async def run_goal_research(
    goal_id: UUID,
    body: ResearchStart,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    await goal_research.run(
        db, user_id=user_id, goal_id=goal_id, suggestion=body.suggestion, label=body.label
    )
    return {"status": "started"}


@router.get("/{goal_id}/report", response_model=MeetReport)
async def goal_report(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetReport:
    """What the meet people report dashboard reads: totals, a weekly chart,
    what shared ground drives answers, how long people take to answer, who
    was left out, and short cards on what to do with the pattern."""
    return await meet_report.report(db, user_id=user_id, goal_id=goal_id)
