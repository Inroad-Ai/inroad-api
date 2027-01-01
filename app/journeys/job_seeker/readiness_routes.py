"""Readiness and the first questions for a job seeker's goal. Behind
INROAD_JOB_SEEKER_READINESS_ENABLED: off, these answer 404 and nothing else
in the journey changes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.analytics import Event, capture
from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.settings import settings
from app.db.session import get_db
from app.journeys.job_seeker.scope import current_goal_id
from app.pipelines.job_seeker.schemas.readiness import QuestionAnswers, ReadinessOut
from app.pipelines.job_seeker.services import readiness as readiness_service

_DISABLED = AppError(
    "job_seeker_readiness_disabled",
    "The readiness check is not switched on yet.",
    status_code=404,
)


def _enabled() -> None:
    if not settings.job_seeker_readiness_enabled:
        raise _DISABLED


# current_goal_id refuses a goal that is not the caller's own job search.
router = APIRouter(
    prefix="/readiness",
    tags=["job-seeker-readiness"],
    dependencies=[Depends(_enabled), Depends(current_goal_id)],
)


@router.get("", response_model=ReadinessOut)
async def get_readiness(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ReadinessOut:
    """How ready the profile is for a search, what to fix first, and the
    (at most three) questions to ask now."""
    return await readiness_service.get_readiness(db, user_id=user_id)


@router.post("/answers", response_model=ReadinessOut)
async def post_answers(
    body: QuestionAnswers,
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ReadinessOut:
    """Saves the answers given, partial or whole, and returns readiness again
    with the questions recomputed from the profile as it now stands."""
    readiness = await readiness_service.save_answers(db, user_id=user_id, answers=body)
    capture(Event.profile_updated, user_id=user_id)
    return readiness
