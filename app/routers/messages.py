"""/api/messages: every email thread of the current goal, whatever its state."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.journeys.job_seeker.scope import selected_goal_id
from app.schemas.messages import MessageList
from app.services import messages as messages_service

router = APIRouter(prefix="/messages", tags=["messages"])


@router.get("", response_model=MessageList)
async def threads(
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MessageList:
    return await messages_service.message_list(db, user_id=user_id, goal_id=goal_id)
