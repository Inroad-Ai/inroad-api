from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class AdminJobAccepted(BaseModel):
    job_id: UUID
    status: str


class AdminJobStatus(BaseModel):
    job_id: UUID
    kind: str
    status: str
    error_code: str | None = None
    expires_at: datetime | None = None
    download_url: str | None = None
