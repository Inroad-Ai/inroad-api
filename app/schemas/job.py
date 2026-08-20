"""Response shapes for the jobs endpoint."""

from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    company_name: str
    domain: str
    url: Optional[str] = None
    source: Optional[str] = None
    discovered_at: datetime


class JobListResponse(BaseModel):
    items: list[JobOut]
    page: int
    page_size: int
    total: int
