from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.send_guard import DoNotContactIn, DoNotContactOut
from app.services import send_guard as send_guard_service

router = APIRouter(prefix="/api/do-not-contact", tags=["do-not-contact"])


@router.get("", response_model=list[DoNotContactOut])
async def list_blocked(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> list[DoNotContactOut]:
    rows = await send_guard_service.list_blocked(db, user_id=user_id)
    return [DoNotContactOut.model_validate(row) for row in rows]


@router.post("", response_model=DoNotContactOut, status_code=status.HTTP_201_CREATED)
async def add_blocked(
    body: DoNotContactIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> DoNotContactOut:
    row = await send_guard_service.add_blocked(db, user_id=user_id, body=body)
    return DoNotContactOut.model_validate(row)


@router.delete("/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_blocked(
    entry_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await send_guard_service.remove_blocked(db, user_id=user_id, entry_id=entry_id)
