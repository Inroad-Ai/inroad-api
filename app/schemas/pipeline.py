"""Response shapes for the company-match run endpoints."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PipelineRunStatus(str, Enum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"


class PipelineRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: PipelineRunStatus
    error: Optional[str] = None
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class MatchRunResult(PipelineRunOut):
    # Empty until status is completed - and stays empty on a completed run
    # that matched nothing, which is a valid, honest outcome, not a failure.
    matched_company_ids: list[UUID] = Field(default_factory=list)
