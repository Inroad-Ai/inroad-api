"""No settings-by-id route on purpose: the token decides whose settings
these are, never a path parameter."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.settings import UserSettingsOut, UserSettingsUpdate
from app.services import settings as settings_service

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("", response_model=UserSettingsOut)
async def get_settings(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> UserSettingsOut:
    return await settings_service.get_settings(db, user_id=user_id)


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
    )
