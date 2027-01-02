from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.admin_permissions import AdminPermission


class ExchangeLoginCodeRequest(BaseModel):
    code: str = Field(min_length=20, max_length=256)
    # From the admin app's sign-in cookie.
    browser_key: str = Field(min_length=32, max_length=256)


class ExchangeLoginCodeResponse(BaseModel):
    session_token: str
    expires_at: datetime


class AdminMeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    role: str
    permissions: list[AdminPermission]
    session_expires_at: datetime
