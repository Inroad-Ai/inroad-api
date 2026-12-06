from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.today import SnoozeIn, TodayKind, TodayQueue
from app.services import today as today_service

router = APIRouter(prefix="/api/today", tags=["today"])


@router.get("", response_model=TodayQueue)
async def get_queue(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> TodayQueue:
    return await today_service.queue(db, user_id=user_id)


@router.post("/items/{kind}/{company_id}/snooze", status_code=status.HTTP_204_NO_CONTENT)
async def snooze_item(
    kind: TodayKind,
    company_id: UUID,
    body: SnoozeIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await today_service.snooze(
        db, user_id=user_id, company_id=company_id, kind=kind, days=body.days
    )


@router.post("/items/{kind}/{company_id}/done", status_code=status.HTTP_204_NO_CONTENT)
async def finish_item(
    kind: TodayKind,
    company_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await today_service.done(db, user_id=user_id, company_id=company_id, kind=kind)


@router.delete("/items/{kind}/{company_id}", status_code=status.HTTP_204_NO_CONTENT)
async def undo_item(
    kind: TodayKind,
    company_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await today_service.undo(db, user_id=user_id, company_id=company_id, kind=kind)
