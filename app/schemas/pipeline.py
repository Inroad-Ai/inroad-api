"""Response shapes for pipeline run endpoints (company matching, outreach
drafting)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PipelineRunStatus(StrEnum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"


class PipelineRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: PipelineRunStatus
    # A message written for the user, and a code to branch on.
    error: str | None = None
    error_code: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class MatchRunResult(PipelineRunOut):
    # Empty until status is completed - and stays empty on a completed run
    # that matched nothing, which is a valid, honest outcome, not a failure.
    matched_company_ids: list[UUID] = Field(default_factory=list)
