"""/api/review: the drafts waiting for the person, across everyone they are
writing to for the current goal. Sending stays on each person's page."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.journeys.job_seeker.scope import current_goal_id
from app.schemas.outreach import ReviewQueue
from app.services import outreach as outreach_service

router = APIRouter(prefix="/api/review", tags=["review"])


@router.get("", response_model=ReviewQueue)
async def waiting(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ReviewQueue:
    items = await outreach_service.waiting_for_review(db, user_id=user_id, goal_id=goal_id)
    return ReviewQueue(items=items)
