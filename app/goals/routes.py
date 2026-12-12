from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.goals import service
from app.goals.schemas import GoalCreate, GoalListOut, GoalOut, GoalUpdate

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
    return GoalOut.model_validate(await service.create_goal(db, user_id=user_id, body=body))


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
        await service.update_goal(db, user_id=user_id, goal_id=goal_id, body=body)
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
