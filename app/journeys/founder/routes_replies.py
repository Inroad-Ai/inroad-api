"""The reply to a customer who answered. Mounted on the founder outreach
router (outreach_routes.py)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_WRITE_PER_USER
from app.db.session import get_db
from app.journeys.founder import replies
from app.journeys.founder.reply_schemas import FounderReply, FounderReplyIn

router = APIRouter(prefix="/outreach/{person_id}")
_PAID = [Depends(limit_by_user(FOUNDER_WRITE_PER_USER))]


@router.post("/reply", response_model=FounderReply, dependencies=_PAID)
async def post_reply(
    goal_id: UUID,
    person_id: UUID,
    body: FounderReplyIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderReply:
    return await replies.write_reply(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, body=body
    )
