"""Reminders and notifications. Mounted on the founder's outreach router
(/api/goals/{goal_id}/founder)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_REMINDER_PER_USER
from app.db.session import get_db
from app.journeys.founder import reminders
from app.pipelines.founder_customers.schemas.reminders import (
    FounderNotices,
    FounderNoticeSettingsIn,
    FounderReminderChange,
    FounderReminderIn,
    FounderReminderOut,
)

router = APIRouter()
_WRITE = [Depends(limit_by_user(FOUNDER_REMINDER_PER_USER))]


@router.get("/reminders", response_model=list[FounderReminderOut])
async def list_reminders(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[FounderReminderOut]:
    """Open reminders and the ones done in the last two weeks, soonest first."""
    return await reminders.list_reminders(db, user_id=user_id, goal_id=goal_id)


@router.post("/reminders", response_model=FounderReminderOut, status_code=201, dependencies=_WRITE)
async def add_reminder(
    goal_id: UUID,
    body: FounderReminderIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderReminderOut:
    return await reminders.add_reminder(db, user_id=user_id, goal_id=goal_id, body=body)


@router.patch("/reminders/{reminder_id}", response_model=FounderReminderOut, dependencies=_WRITE)
async def change_reminder(
    goal_id: UUID,
    reminder_id: UUID,
    body: FounderReminderChange,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderReminderOut:
    """Marks it done or not done, or changes its date or note."""
    return await reminders.change_reminder(
        db, user_id=user_id, goal_id=goal_id, reminder_id=reminder_id, body=body
    )


@router.delete("/reminders/{reminder_id}", status_code=204, dependencies=_WRITE)
async def remove_reminder(
    goal_id: UUID,
    reminder_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await reminders.remove_reminder(db, user_id=user_id, goal_id=goal_id, reminder_id=reminder_id)
    return Response(status_code=204)


@router.get("/notifications", response_model=FounderNotices)
async def list_notices(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderNotices:
    return await reminders.notices(db, user_id=user_id, goal_id=goal_id)


@router.post("/notifications/read", response_model=FounderNotices, dependencies=_WRITE)
async def mark_notices_read(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderNotices:
    return await reminders.mark_read(db, user_id=user_id, goal_id=goal_id)


@router.put("/notifications/settings", response_model=FounderNotices, dependencies=_WRITE)
async def put_notice_settings(
    goal_id: UUID,
    body: FounderNoticeSettingsIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderNotices:
    return await reminders.set_muted(db, user_id=user_id, goal_id=goal_id, muted=body.muted)
