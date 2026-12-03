from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

from app.core.admin_audit import AdminReason


class AdminItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    name: str
    role: str
    status: str
    created_at: datetime
    last_login_at: datetime | None


class AdminListPage(BaseModel):
    items: list[AdminItem]
    next_cursor: str | None = None


class AdminInviteIn(BaseModel):
    email: EmailStr = Field(max_length=320)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    role: str = Field(pattern="^(viewer|support|operator|owner)$")
    reason: AdminReason
    note: str | None = Field(default=None, max_length=500)


class AdminUpdateIn(BaseModel):
    role: str | None = Field(default=None, pattern="^(viewer|support|operator|owner)$")
    status: str | None = Field(default=None, pattern="^(active|disabled)$")
    reason: AdminReason
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def requires_change(self) -> AdminUpdateIn:
        if self.role is None and self.status is None:
            raise ValueError("role or status is required")
        return self
