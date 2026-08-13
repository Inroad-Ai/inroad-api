from __future__ import annotations

import uuid
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class WorkPreferenceOption(str, Enum):
    remote = "remote"
    hybrid = "hybrid"
    onsite = "onsite"
    relocation = "relocation"


class ProfileUpsert(BaseModel):
    """Storage paths stay optional until file uploads migrate off Supabase
    Storage, which a native-auth session cannot reach."""

    first_name: str = Field(min_length=1, max_length=200)
    last_name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    phone: str = Field(min_length=1, max_length=50)
    resume_storage_path: Optional[str] = None
    career_arc_storage_path: Optional[str] = None
    work_preference: list[WorkPreferenceOption] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=list)


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    first_name: str
    last_name: str
    email: str
    phone: str
    resume_storage_path: Optional[str]
    resume_parsed_json: Optional[dict[str, Any]]
    career_arc_storage_path: Optional[str]
    work_preference: list[WorkPreferenceOption]
    target_roles: list[str]
