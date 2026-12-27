from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.journeys.job_seeker.scope import selected_goal_id
from app.schemas.outreach import BatchApproveIn, BatchApproveOut, ScheduledEmailList
from app.services import outreach_batch, outreach_queue

router = APIRouter(prefix="/outreach", tags=["outreach"])


@router.post("/approve-batch", response_model=BatchApproveOut)
async def approve_batch(
    body: BatchApproveIn,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> BatchApproveOut:
    """Schedules the saved email draft for each person, spread out from
    `start_at`. People the send guard refuses come back in `skipped`."""
    return await outreach_batch.approve_batch(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_ids=body.person_ids,
        sequence_index=body.sequence_index,
        start_at=body.start_at,
    )


@router.get("/scheduled", response_model=ScheduledEmailList)
async def list_scheduled(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ScheduledEmailList:
    """Every email queued to go out, across goals, soonest first."""
    return await outreach_queue.list_scheduled(db, user_id=user_id)


@router.delete("/scheduled/{draft_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_scheduled(
    draft_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await outreach_queue.cancel(db, user_id=user_id, draft_id=draft_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
