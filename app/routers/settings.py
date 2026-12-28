"""No settings-by-id route on purpose: the token decides whose settings
these are, never a path parameter."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.journeys.job_seeker.scope import current_goal_id
from app.schemas.llm import LLMAssignmentOut, LLMAssignmentUpsert, LLMModelsOut, LLMPurpose
from app.schemas.match_rating import LearningOut
from app.schemas.settings import UserSettingsOut, UserSettingsUpdate
from app.schemas.work import UsageOut
from app.services import llm_assignments as llm_assignments_service
from app.services import match_ratings as match_ratings_service
from app.services import settings as settings_service
from app.services import usage as usage_service

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("", response_model=UserSettingsOut)
async def get_settings(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> UserSettingsOut:
    return await settings_service.get_settings(db, user_id=user_id)


@router.get("/usage", response_model=UsageOut)
async def get_usage(user_id: UUID = Depends(require_user_id)) -> UsageOut:
    """How much of each limit is used; reading it uses none."""
    return await usage_service.read(user_id=user_id)


@router.put("", response_model=UserSettingsOut)
async def put_settings(
    body: UserSettingsUpdate,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> UserSettingsOut:
    return await settings_service.update_settings(
        db,
        user_id=user_id,
        follow_up_cadence=body.follow_up_cadence,
        opportunity_alerts_enabled=body.opportunity_alerts_enabled,
        daily_review_enabled=body.daily_review_enabled,
        sending_mode=body.sending_mode,
        auto_follow_ups=body.auto_follow_ups,
        routine=body.routine,
        writing_rules=body.writing_rules,
        writing_tone=body.writing_tone,
    )


@router.get("/llm", response_model=list[LLMAssignmentOut])
async def list_llm_assignments(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[LLMAssignmentOut]:
    assignments = await llm_assignments_service.list_assignments(db, user_id=user_id)
    return [LLMAssignmentOut.model_validate(assignment) for assignment in assignments]


@router.get("/llm/models", response_model=LLMModelsOut)
async def list_llm_models(_: UUID = Depends(require_user_id)) -> LLMModelsOut:
    """The models a user may choose per provider. The web shows only these."""
    return llm_assignments_service.list_models()


@router.put("/llm/{purpose}", response_model=LLMAssignmentOut)
async def put_llm_assignment(
    purpose: LLMPurpose,
    body: LLMAssignmentUpsert,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> LLMAssignmentOut:
    assignment = await llm_assignments_service.set_assignment(
        db, user_id=user_id, purpose=purpose, provider=body.provider, model=body.model
    )
    return LLMAssignmentOut.model_validate(assignment)


@router.delete("/llm/{purpose}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_llm_assignment(
    purpose: LLMPurpose,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await llm_assignments_service.clear_assignment(db, user_id=user_id, purpose=purpose)


@router.get("/learning", response_model=LearningOut)
async def get_learning(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> LearningOut:
    return await match_ratings_service.learning(db, user_id=user_id, goal_id=goal_id)


@router.delete("/learning", response_model=LearningOut)
async def reset_learning(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> LearningOut:
    """Forgets every rating, here and in inroad-intelligence."""
    return await match_ratings_service.reset(db, user_id=user_id, goal_id=goal_id)
