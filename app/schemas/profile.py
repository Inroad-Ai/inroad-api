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
    first_name: str = Field(min_length=1, max_length=200)
    last_name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    phone: str = Field(min_length=1, max_length=50)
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
    resume_parsed_json: Optional[dict[str, Any]]
    career_arc_parsed_json: Optional[dict[str, Any]]
    work_preference: list[WorkPreferenceOption]
    target_roles: list[str]
