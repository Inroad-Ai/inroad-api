from __future__ import annotations

from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.db.session import get_db
from app.goals import db as goals_db
from app.goals import service as goals_service
from app.journeys.job_seeker import service as job_seeker_service
from app.journeys.job_seeker.service import JOURNEY

GOAL_HEADER = "x-inroad-goal"
_NOT_FOUND = AppError("goal_not_found", "Goal not found", status_code=404)


async def current_goal_id(
    request: Request,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> UUID:
    """The goal a job_seeker route acts on: the one in the path; else the one
    the person selected in the web app (X-Inroad-Goal) when it is one of their
    own job searches; else their default job search. A person with none gets
    a 404: onboarding creates the goal, a request never does."""
    raw = request.path_params.get("goal_id")
    if raw is None:
        selected = await _selected_job_search(request, user_id, db)
        if selected is not None:
            return selected
        goal = await job_seeker_service.current_default_goal(db, user_id=user_id)
        if goal is None:
            raise _NOT_FOUND
        return goal.id
    try:
        goal_id = UUID(str(raw))
    except ValueError as exc:
        raise _NOT_FOUND from exc
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != JOURNEY:
        raise _NOT_FOUND
    return goal.id


async def current_job_search(request: Request, user_id: UUID, db: AsyncSession) -> UUID | None:
    """As current_goal_id, for reads: a person with no job search stays without
    one rather than getting a default made for them."""
    selected = await _selected_job_search(request, user_id, db)
    if selected is not None:
        return selected
    goal = await job_seeker_service.find_default_goal(db, user_id=user_id)
    return goal.id if goal else None


async def selected_goal_id(
    request: Request,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> UUID:
    """As current_goal_id, but the selected goal may be any of the person's
    goals: drafts and messages exist for founder goals too (Ask writes them)."""
    if request.path_params.get("goal_id") is None:
        selected = await _selected_goal(request, user_id, db, journey=None)
        if selected is not None:
            return selected
    return await current_goal_id(request, user_id, db)


async def _selected_job_search(request: Request, user_id: UUID, db: AsyncSession) -> UUID | None:
    return await _selected_goal(request, user_id, db, journey=JOURNEY)


async def _selected_goal(
    request: Request, user_id: UUID, db: AsyncSession, *, journey: str | None
) -> UUID | None:
    """The header's goal, only if it is this person's (and of `journey`, when
    given). The web sends whichever goal is selected, so anything else is
    ignored rather than refused."""
    try:
        goal_id = UUID(request.headers.get(GOAL_HEADER, ""))
    except ValueError:
        return None
    goal = await goals_db.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal is None or (journey is not None and goal.journey != journey):
        return None
    return goal.id
