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

    provided_resume_fields = _RESUME_FIELDS.intersection(data.model_fields_set)
    if provided_resume_fields:
        existing = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
        parsed = dict(existing.resume_parsed_json or {}) if existing else {}

        if "summary" in provided_resume_fields:
            parsed["summary"] = data.summary or None

        for field in provided_resume_fields - {"summary"}:
            entries = getattr(data, field)
            if entries is None:
                continue
            parsed[field] = [
                entry if isinstance(entry, str) else entry.model_dump() for entry in entries
            ]

        values["resume_parsed_json"] = parsed

    return await profiles_db.upsert_profile(db, user_id=user_id, values=values)
