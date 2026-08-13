from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import profiles as profiles_db
from app.models.profile import Profile
from app.schemas.profile import ProfileUpsert

_PROFILE_NOT_FOUND = AppError(
    "profile_not_found", "No profile yet for this account", status_code=404
)


async def get_profile(db: AsyncSession, *, user_id: UUID) -> Profile:
    """404s rather than returning None: the frontend routes on "no profile
    yet" and has to tell it apart from a profile that loaded empty."""
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    if profile is None:
        raise _PROFILE_NOT_FOUND
    return profile


async def save_profile(
    db: AsyncSession, *, user_id: UUID, data: ProfileUpsert
) -> Profile:
    values = data.model_dump()
    values["work_preference"] = [option.value for option in data.work_preference]
    return await profiles_db.upsert_profile(db, user_id=user_id, values=values)
