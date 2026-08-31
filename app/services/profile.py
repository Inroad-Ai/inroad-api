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

# Stored together inside resume_parsed_json rather than as columns.
_RESUME_FIELDS = {
    "skills",
    "work_history",
    "education",
    "projects",
    "certificates",
    "languages",
    "summary",
}


async def get_profile(db: AsyncSession, *, user_id: UUID) -> Profile:
    """404s rather than returning None: the frontend routes on "no profile
    yet" and has to tell it apart from a profile that loaded empty."""
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    if profile is None:
        raise _PROFILE_NOT_FOUND
    return profile


async def save_profile(db: AsyncSession, *, user_id: UUID, data: ProfileUpsert) -> Profile:
    values = data.model_dump(exclude=_RESUME_FIELDS)
    values["work_preference"] = [option.value for option in data.work_preference]

    # Omitted entirely when the caller sent none of the three, so a save from
    # a form that doesn't carry resume data leaves an existing parse alone
    # rather than blanking it. Sending [] clears it; that's the difference.
    if any(getattr(data, field) is not None for field in _RESUME_FIELDS):
        values["resume_parsed_json"] = {
            "summary": data.summary or None,
            "skills": data.skills or [],
            "work_history": [entry.model_dump() for entry in data.work_history or []],
            "education": [entry.model_dump() for entry in data.education or []],
            "projects": [entry.model_dump() for entry in data.projects or []],
            "certificates": [entry.model_dump() for entry in data.certificates or []],
            "languages": [entry.model_dump() for entry in data.languages or []],
        }

    return await profiles_db.upsert_profile(db, user_id=user_id, values=values)
