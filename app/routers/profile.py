"""No profile-by-id route on purpose: the token decides whose profile this
is, never a path parameter."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.analytics import Event, capture
from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.profile import ProfileOut, ProfileUpsert
from app.services import match_rescore
from app.services import matching as matching_service
from app.services import profile as profile_service
from app.services.onboarding import drafts as onboarding_drafts

router = APIRouter(prefix="/api/profile", tags=["profile"])


@router.get("", response_model=ProfileOut)
async def get_profile(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ProfileOut:
    profile = await profile_service.get_profile(db, user_id=user_id)
    return ProfileOut.from_profile(profile)


@router.put("", response_model=ProfileOut)
async def put_profile(
    body: ProfileUpsert,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ProfileOut:
    first_save = not await profile_service.has_profile(db, user_id=user_id)
    profile = await profile_service.save_profile(db, user_id=user_id, data=body)
    await match_rescore.request(user_id)
    if first_save:
        await matching_service.start_first_match(db, user_id=user_id)
        await onboarding_drafts.discard(db, user_id=user_id)
    else:
        capture(Event.profile_updated, user_id=user_id)
    return ProfileOut.from_profile(profile)
