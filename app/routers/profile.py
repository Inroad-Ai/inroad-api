"""No profile-by-id route on purpose: the token decides whose profile this
is, never a path parameter."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth_native import require_user_id
from app.db.session import get_db
from app.schemas.profile import ProfileOut, ProfileUpsert
from app.services import profile as profile_service

router = APIRouter(prefix="/api/v2/profile", tags=["profile"])


@router.get("", response_model=ProfileOut)
async def get_profile(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ProfileOut:
    profile = await profile_service.get_profile(db, user_id=user_id)
    return ProfileOut.model_validate(profile)


@router.put("", response_model=ProfileOut)
async def put_profile(
    body: ProfileUpsert,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ProfileOut:
    profile = await profile_service.save_profile(db, user_id=user_id, data=body)
    return ProfileOut.model_validate(profile)
