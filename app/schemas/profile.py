from __future__ import annotations

import uuid
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models.profile import EXCLUDED_REGION_VALUES
from app.schemas.career_arc import CareerArcDocument
from app.schemas.resume import (
    CertificateEntry,
    EducationEntry,
    LanguageEntry,
    ProjectEntry,
    WorkHistoryEntry,
)

if TYPE_CHECKING:
    from app.models.profile import Profile


_OMIT_VS_EMPTY = (
    "Stored inside resume_parsed_json. Omit the field to leave the saved "
    "resume data untouched; send an empty list to clear it. A form that does "
    "not carry resume data must omit these rather than send empty lists, or "
    "it will wipe the user's parsed resume."
)

_SUMMARY_OMIT_VS_EMPTY = (
    "Stored inside resume_parsed_json. Omit the field to leave the saved "
    "summary untouched; send null or an empty string to clear it."
)


class WorkPreferenceOption(StrEnum):
    remote = "remote"
    hybrid = "hybrid"
    onsite = "onsite"
    relocation = "relocation"


class ShiftOption(StrEnum):
    day = "day"
    night = "night"
    rotating = "rotating"
    evenings = "evenings"
    weekends = "weekends"
    on_call = "on_call"
    per_diem = "per_diem"
    split = "split"
    site_rotation = "site_rotation"


MAX_SPECIALTIES = 6


def clean_texts(values: list[str], *, max_chars: int, limit: int) -> list[str]:
    """Trimmed, blank and case-insensitive repeats dropped, then checked."""
    kept: list[str] = []
    for value in values:
        text = " ".join(str(value).split())
        if not text:
            continue
        if len(text) > max_chars:
            raise ValueError(f"each entry must be at most {max_chars} characters")
        if text.lower() not in (k.lower() for k in kept):
            kept.append(text)
    if len(kept) > limit:
        raise ValueError(f"at most {limit} entries")
    return kept


class RegionOption(StrEnum):
    pakistan = "pakistan"
    middle_east = "middle_east"
    gulf_saudi = "gulf_saudi"
    uae = "uae"
    europe = "europe"
    uk = "uk"
    us = "us"
    canada = "canada"
    worldwide = "worldwide"


def anywhere_stands_alone(values: list[RegionOption]) -> list[RegionOption]:
    """ "Anywhere" already includes every region; beside others it would be
    read as one more region."""
    if RegionOption.worldwide in values:
        return [RegionOption.worldwide]
    return list(dict.fromkeys(values))


def known_places(values: list[str] | None) -> list[str] | None:
    if values is None:
        return None
    kept: list[str] = []
    for value in values:
        place = value.strip()
        place = place.upper() if len(place) == 2 else place.lower()
        # Any two-letter code: the web's country list is wider than ours.
        if place not in EXCLUDED_REGION_VALUES and not (len(place) == 2 and place.isalpha()):
            raise ValueError(f"unknown country or region: {value[:40]}")
        if place not in kept:
            kept.append(place)
    return kept


_PHOTO_HOSTS = frozenset({"avatars.githubusercontent.com", "gravatar.com", "www.gravatar.com"})


class ProfileUpsert(BaseModel):
    first_name: str = Field(min_length=1, max_length=200)
    last_name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    phone: str | None = Field(default=None, min_length=1, max_length=50)
    headline: str | None = Field(
        default=None, max_length=200, description="Omit to keep the saved value; null clears it."
    )
    company: str | None = Field(
        default=None, max_length=200, description="Omit to keep the saved value; null clears it."
    )
    photo_url: str | None = Field(
        default=None,
        max_length=500,
        description="A GitHub or Gravatar picture. Omit to keep the saved one; null removes it.",
    )
    location: str | None = Field(default=None, max_length=200)
    linkedin_url: str | None = Field(default=None, max_length=500)
    github_url: str | None = Field(default=None, max_length=500)
    portfolio_url: str | None = Field(default=None, max_length=500)
    x_url: str | None = Field(default=None, max_length=500)
    work_preference: list[WorkPreferenceOption] = Field(default_factory=list)
    # Where someone open to relocation would move. Only meaningful with
    # "relocation" in work_preference.
    regions: list[RegionOption] = Field(default_factory=list, max_length=9)
    target_roles: list[str] = Field(default_factory=list)
    excluded_places: list[str] | None = Field(
        default=None,
        max_length=60,
        description=(
            "Countries (ISO 3166-1 alpha-2) and regions whose roles are never shown: "
            "onsite, relocation, or remote only there. Omit to leave the saved list "
            "untouched; send an empty list to clear it. Regions: "
            + ", ".join(EXCLUDED_REGION_VALUES)
        ),
    )
    # None and [] mean different things here, which is why these don't default
    # to empty lists like the two above.
    skills: list[str] | None = Field(default=None, description=_OMIT_VS_EMPTY)
    work_history: list[WorkHistoryEntry] | None = Field(default=None, description=_OMIT_VS_EMPTY)
    education: list[EducationEntry] | None = Field(default=None, description=_OMIT_VS_EMPTY)
    projects: list[ProjectEntry] | None = Field(default=None, description=_OMIT_VS_EMPTY)
    certificates: list[CertificateEntry] | None = Field(default=None, description=_OMIT_VS_EMPTY)
    languages: list[LanguageEntry] | None = Field(default=None, description=_OMIT_VS_EMPTY)
    summary: str | None = Field(
        default=None,
        max_length=5000,
        description=_SUMMARY_OMIT_VS_EMPTY,
    )
    career_arc: CareerArcDocument | None = Field(
        default=None,
        description=(
            "Stored in career_arc_parsed_json. Omit to leave the saved career arc "
            "untouched; send null to clear it."
        ),
    )
    stated_years: float | None = Field(
        default=None,
        ge=0,
        le=60,
        description="Years of experience the person states. Omit to keep; null clears.",
    )
    career_field: str | None = Field(
        default=None,
        max_length=40,
        pattern=r"^[a-z_]+$",
        description=(
            "The field the person picked (see /readiness field_options). Omit to keep; "
            "null goes back to detecting it from job titles."
        ),
    )
    specialties: list[str] | None = Field(
        default=None, description="Omit to keep the saved list; send [] to clear it."
    )
    shifts: list[ShiftOption] | None = Field(
        default=None, description="Omit to keep the saved list; send [] to clear it."
    )

    @field_validator("photo_url")
    @classmethod
    def _picture_host(cls, value: str | None) -> str | None:
        # The browser loads this address, so only the two sites we read pictures from.
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme != "https" or (parts.hostname or "") not in _PHOTO_HOSTS:
            raise ValueError("photo_url must be a GitHub or Gravatar picture")
        return value

    @field_validator("specialties")
    @classmethod
    def _specialties(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return clean_texts(values, max_chars=60, limit=MAX_SPECIALTIES)

    @field_validator("shifts")
    @classmethod
    def _shifts(cls, values: list[ShiftOption] | None) -> list[ShiftOption] | None:
        return None if values is None else list(dict.fromkeys(values))

    @field_validator("regions")
    @classmethod
    def _anywhere_stands_alone(cls, values: list[RegionOption]) -> list[RegionOption]:
        return anywhere_stands_alone(values)

    @field_validator("excluded_places")
    @classmethod
    def _known_places(cls, values: list[str] | None) -> list[str] | None:
        return known_places(values)


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    first_name: str
    last_name: str
    email: str
    phone: str | None
    headline: str | None = None
    company: str | None = None
    photo_url: str | None = None
    location: str | None
    linkedin_url: str | None
    github_url: str | None
    portfolio_url: str | None
    x_url: str | None
    resume_parsed_json: dict[str, Any] | None
    career_arc_parsed_json: dict[str, Any] | None
    career_arc: CareerArcDocument | None = None
    work_preference: list[WorkPreferenceOption]
    regions: list[RegionOption] = Field(default_factory=list)
    excluded_places: list[str] = Field(default_factory=list)
    target_roles: list[str]
    stated_years: float | None = None
    career_field: str | None = None
    specialties: list[str] = Field(default_factory=list)
    shifts: list[ShiftOption] = Field(default_factory=list)
    summary: str | None = None
    skills: list[str] = Field(default_factory=list)
    work_history: list[WorkHistoryEntry] = Field(default_factory=list)
    education: list[EducationEntry] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)
    certificates: list[CertificateEntry] = Field(default_factory=list)
    languages: list[LanguageEntry] = Field(default_factory=list)

    @classmethod
    def from_profile(cls, profile: Profile) -> ProfileOut:
        """The resume fields live inside resume_parsed_json but read back
        flat, so what a caller sends to PUT is what it gets from GET.
        resume_parsed_json stays on the response too: it is the existing
        contract, and "is there a parse at all" is what the settings page
        reads it for."""
        parsed = profile.resume_parsed_json or {}
        return cls.model_validate(profile).model_copy(
            update={
                "summary": parsed.get("summary") or None,
                "skills": parsed.get("skills") or [],
                "work_history": [
                    WorkHistoryEntry.model_validate(entry)
                    for entry in parsed.get("work_history") or []
                ],
                "education": [
                    EducationEntry.model_validate(entry) for entry in parsed.get("education") or []
                ],
                "projects": [
                    ProjectEntry.model_validate(entry) for entry in parsed.get("projects") or []
                ],
                "certificates": [
                    CertificateEntry.model_validate(entry)
                    for entry in parsed.get("certificates") or []
                ],
                "languages": [
                    LanguageEntry.model_validate(entry) for entry in parsed.get("languages") or []
                ],
                "career_arc": (
                    CareerArcDocument.model_validate(profile.career_arc_parsed_json)
                    if profile.career_arc_parsed_json
                    else None
                ),
            }
        )
