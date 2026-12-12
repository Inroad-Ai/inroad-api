from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DoNotContactIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["email", "domain"]
    value: str = Field(min_length=3, max_length=254)
    reason: str | None = Field(default=None, max_length=500)


class DoNotContactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: Literal["email", "domain"]
    value: str
    reason: str | None
    created_at: datetime
