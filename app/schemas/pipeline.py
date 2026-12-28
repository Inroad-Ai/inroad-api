"""Response shapes for pipeline run endpoints (company matching, outreach
drafting)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.job_match import Widen, WidenOption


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


class LeftOut(BaseModel):
    """Openings a scan checked and did not keep, by why, in plain words."""

    reason: str
    count: int


class Nudge(BaseModel):
    """One profile change that would open more up, and the page action for it."""

    text: str
    action: Literal[
        "add_where",
        "add_remote",
        "open_relocation",
        "pick_regions",
        "add_role",
        "check_history",
        "add_skills",
        "add_history",
        "add_projects",
    ]


class MatchStartIn(BaseModel):
    """Wider for this one search; the profile stays as it is."""

    widen: list[Widen] = Field(default_factory=list, max_length=len(Widen))


class RunStep(BaseModel):
    """One thing inroad-agents did or is doing for a handed-off run."""

    label: str
    state: Literal["running", "done", "failed"]
    detail: str | None = None


class MatchRunResult(PipelineRunOut):
    # Filled as soon as the matches are saved, while their research is still
    # running; empty on a run that matched nothing, which is a valid, honest
    # outcome, not a failure.
    matched_company_ids: list[UUID] = Field(default_factory=list)
    # The matched companies whose research has finished so far.
    researched_company_ids: list[UUID] = Field(default_factory=list)
    # How many openings the scan checked, and why the rest were left out,
    # most common first: "No new matches" with no reason reads as broken.
    checked: int = 0
    left_out: list[LeftOut] = Field(default_factory=list)
    # Why the list may be incomplete, in words for the user (searches that did
    # not answer): an empty result must not read as "nothing fits you".
    notes: list[str] = Field(default_factory=list)
    # What to change on the profile when nothing fit, from why the openings
    # were left out: a way forward, never a lowered bar.
    suggestions: list[str] = Field(default_factory=list)
    # The same changes as suggestions, kept even when matches were found, each with
    # the profile action that does it.
    nudges: list[Nudge] = Field(default_factory=list)
    # Wider searches that would have kept something this one left out.
    widen_options: list[WidenOption] = Field(default_factory=list)
    # What this search was widened by.
    widened: list[Widen] = Field(default_factory=list)
    # Where the scan is, for a progress line: "searching" until the job-board
    # search and checks are done, "ranking" until the matches are saved,
    # "researching" while their reports are written, "done" when it ended.
    stage: Literal["searching", "ranking", "researching", "done"] = "searching"
    # Set only on GET /match/latest, when the newest run failed or saved no
    # matches but an earlier run did: that earlier run's id, so the page can
    # still show its matches. Null otherwise.
    last_with_matches: UUID | None = None
    # Set only on GET /match/latest while inroad-agents is working on the run.
    steps: list[RunStep] = Field(default_factory=list)


class MatchRunListResponse(BaseModel):
    """The caller's match runs, newest first."""

    items: list[MatchRunResult]
