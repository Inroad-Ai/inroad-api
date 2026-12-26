from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class SendLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    person_id: UUID
    person_name: str | None = None
    email: str | None = None
    sequence_index: int
    action: str
    reason: str
    send_at: datetime | None = None
    created_at: datetime


class SendLogList(BaseModel):
    items: list[SendLogOut]
    total: int
