from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.schemas.admin.users import CursorPage


class AdminAuditEventOut(BaseModel):
    id: UUID
    created_at: datetime
    admin_user_id: UUID | None
    admin_email: str | None
    action: str
    target_type: str | None
    target_id: str | None
    target_user_id: UUID | None
    target_user_email: str | None
    reason: str | None
    note: str | None
    outcome: str
    details: dict[str, object]
    request_id: str | None


class AdminAuditPage(CursorPage):
    items: list[AdminAuditEventOut]
