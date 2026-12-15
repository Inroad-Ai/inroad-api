from __future__ import annotations

from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.db.session import get_db
from app.goals import service as goals_service
from app.journeys.job_seeker import service as job_seeker_service
from app.journeys.job_seeker.service import JOURNEY

_NOT_FOUND = AppError("goal_not_found", "Goal not found", status_code=404)


async def current_goal_id(
    request: Request,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> UUID:
    """The goal a job_seeker route acts on: the one in the path, or on the
    pre-goals paths the person's default job search. A person with none gets
    a 404: onboarding creates the goal, a request never does."""
    raw = request.path_params.get("goal_id")
    if raw is None:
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
