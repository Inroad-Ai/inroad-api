from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import profiles as profiles_db
from app.models.profile import Profile
from app.pipelines.state import ProfileSnapshot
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

# Columns a caller may leave out to keep what is saved.
_KEPT_WHEN_OMITTED = (
    "stated_years",
    "career_field",
    "specialties",
    "shifts",
    "headline",
    "company",
    "photo_url",
)


async def get_profile(db: AsyncSession, *, user_id: UUID) -> Profile:
    """404s rather than returning None: the frontend routes on "no profile
    yet" and has to tell it apart from a profile that loaded empty."""
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    if profile is None:
        raise _PROFILE_NOT_FOUND
    return profile


def snapshot(profile: Profile) -> ProfileSnapshot:
    resume = profile.resume_parsed_json or {}
    return ProfileSnapshot(
        target_roles=profile.target_roles,
        work_preference=profile.work_preference,
        regions=profile.regions,
        excluded_places=profile.excluded_places,
        location=profile.location,
        skills=resume.get("skills") or [],
        work_history=resume.get("work_history") or [],
        projects=resume.get("projects") or [],
        education=resume.get("education") or [],
        summary=resume.get("summary"),
        stated_years=profile.stated_years,
        stated_years_at=profile.stated_years_at,
        career_field=profile.career_field,
        specialties=profile.specialties,
        shifts=profile.shifts,
    )


async def find_snapshot(db: AsyncSession, *, user_id: UUID) -> ProfileSnapshot | None:
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    return snapshot(profile) if profile is not None else None


async def save_profile(db: AsyncSession, *, user_id: UUID, data: ProfileUpsert) -> Profile:
    values = data.model_dump(exclude=_RESUME_FIELDS | {"career_arc"})
    values["work_preference"] = [option.value for option in data.work_preference]
    values["regions"] = list(dict.fromkeys(option.value for option in data.regions))
    if data.excluded_places is None:
        values.pop("excluded_places")
    for column in _KEPT_WHEN_OMITTED:
        if column not in data.model_fields_set:
            values.pop(column)
    for column in ("specialties", "shifts"):
        # A list is cleared with [], never null: null means "leave it".
        if values.get(column, []) is None:
            values.pop(column)
    if data.shifts is not None:
        values["shifts"] = [shift.value for shift in data.shifts]
    if "stated_years" in values:
        # The answer is aged from when it changed, so re-saving the same
        # number from the form must not restart the clock.
        stored = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
        if stored is not None and stored.stated_years == data.stated_years:
            values.pop("stated_years")
        else:
            values["stated_years_at"] = datetime.now(UTC) if data.stated_years is not None else None

    provided_resume_fields = _RESUME_FIELDS.intersection(data.model_fields_set)
    if provided_resume_fields:
        parsed = {}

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

    if "career_arc" in data.model_fields_set:
        values["career_arc_parsed_json"] = (
            data.career_arc.model_dump(mode="json") if data.career_arc else None
        )

    return await profiles_db.upsert_profile(db, user_id=user_id, values=values)


async def has_profile(db: AsyncSession, *, user_id: UUID) -> bool:
    return await profiles_db.get_profile_by_user_id(db, user_id=user_id) is not None
