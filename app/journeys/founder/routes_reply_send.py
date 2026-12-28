"""Sending the founder's answer, now or later. Mounted on the founder outreach router
(outreach_routes.py)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_WRITE_PER_USER
from app.db.session import get_db
from app.journeys.founder import reply_schedule, reply_send
from app.journeys.founder.reply_schemas import (
    FounderReplyScheduleIn,
    FounderReplySendIn,
    FounderReplySentOut,
    FounderScheduledReplyOut,
)

router = APIRouter(prefix="/outreach/{person_id}")


@router.post(
    "/reply/send",
    response_model=FounderReplySentOut,
    dependencies=[Depends(limit_by_user(FOUNDER_WRITE_PER_USER))],
)
async def post_reply_send(
    goal_id: UUID,
    person_id: UUID,
    body: FounderReplySendIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderReplySentOut:
    """Irreversible: called only when the founder confirms Send."""
    return await reply_send.send_reply(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, body=body
    )


@router.get("/reply/scheduled", response_model=FounderScheduledReplyOut | None)
async def get_scheduled_reply(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderScheduledReplyOut | None:
    return await reply_schedule.get_scheduled(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )


@router.put(
    "/reply/scheduled",
    response_model=FounderScheduledReplyOut,
    dependencies=[Depends(limit_by_user(FOUNDER_WRITE_PER_USER))],
)
async def put_scheduled_reply(
    goal_id: UUID,
    person_id: UUID,
    body: FounderReplyScheduleIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderScheduledReplyOut:
    """Called only when the founder confirms. Replaces a reply already waiting."""
    return await reply_schedule.schedule(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, body=body
    )


@router.delete("/reply/scheduled", status_code=204)
async def delete_scheduled_reply(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await reply_schedule.cancel(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return Response(status_code=204)
