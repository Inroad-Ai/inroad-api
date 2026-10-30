from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.schemas.admin.users import CursorPage


class AdminRunItem(BaseModel):
    id: UUID
    source: Literal["pipeline", "research"]
    user_id: UUID
    kind: str
    status: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None
    error: str | None = None
    partial: bool = False
    company_id: UUID | None = None
    company_domain: str | None = None


class AdminRunPage(CursorPage):
    items: list[AdminRunItem]


class AdminPipelineStep(BaseModel):
    id: UUID
    step_name: str
    status: str
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class AdminRunDetail(AdminRunItem):
    pipeline_steps: list[AdminPipelineStep] = []
    elapsed_ms: int | None = None
    from_cache: bool | None = None


class AdminFailureItem(AdminRunItem):
    pass


class AdminFailurePage(CursorPage):
    items: list[AdminFailureItem]
