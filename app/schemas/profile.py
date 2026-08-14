from __future__ import annotations

import uuid
from enum import Enum
from typing import TYPE_CHECKING, Any, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.schemas.resume import EducationEntry, WorkHistoryEntry

if TYPE_CHECKING:
    from app.models.profile import Profile


class WorkPreferenceOption(str, Enum):
    remote = "remote"
    hybrid = "hybrid"
    onsite = "onsite"
    relocation = "relocation"


class ProfileUpsert(BaseModel):
    first_name: str = Field(min_length=1, max_length=200)
    last_name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    phone: str = Field(min_length=1, max_length=50)
    location: Optional[str] = Field(default=None, max_length=200)
    linkedin_url: Optional[str] = Field(default=None, max_length=500)
    github_url: Optional[str] = Field(default=None, max_length=500)
    portfolio_url: Optional[str] = Field(default=None, max_length=500)
    work_preference: list[WorkPreferenceOption] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=list)
    # None and [] mean different things here, which is why these don't default
    # to empty lists like the two above: None leaves resume_parsed_json
    # untouched, so the Settings form saving without them can't wipe a parse,
    # while [] is a caller deliberately clearing one.
    skills: Optional[list[str]] = None
    work_history: Optional[list[WorkHistoryEntry]] = None
    education: Optional[list[EducationEntry]] = None


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    first_name: str
    last_name: str
    email: str
    phone: str
    location: Optional[str]
    linkedin_url: Optional[str]
    github_url: Optional[str]
    portfolio_url: Optional[str]
    resume_parsed_json: Optional[dict[str, Any]]
    career_arc_parsed_json: Optional[dict[str, Any]]
    work_preference: list[WorkPreferenceOption]
    target_roles: list[str]
    skills: list[str] = Field(default_factory=list)
    work_history: list[WorkHistoryEntry] = Field(default_factory=list)
    education: list[EducationEntry] = Field(default_factory=list)

    @classmethod
    def from_profile(cls, profile: "Profile") -> "ProfileOut":
        """The three resume lists live inside resume_parsed_json but read back
        flat, so what a caller sends to PUT is what it gets from GET.
        resume_parsed_json stays on the response too: it is the existing
        contract, and "is there a parse at all" is what the settings page
        reads it for."""
        parsed = profile.resume_parsed_json or {}
        return cls.model_validate(profile).model_copy(
            update={
                "skills": parsed.get("skills") or [],
                "work_history": [
                    WorkHistoryEntry.model_validate(entry)
                    for entry in parsed.get("work_history") or []
                ],
                "education": [
                    EducationEntry.model_validate(entry)
                    for entry in parsed.get("education") or []
                ],
            }
        )
