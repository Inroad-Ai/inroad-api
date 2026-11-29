"""Business logic for the company-match run: starting one (reusing an
active run rather than queueing a second for the same click) and reading
one back with its result."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.schemas.pipeline import LeftOut, MatchRunResult
from app.services import pipeline_runs as pipeline_runs_service

_KIND = "company_match"
_RUN_NOT_FOUND = AppError("match_run_not_found", "Match run not found", status_code=404)


async def start_match_run(db: AsyncSession, *, user_id: UUID) -> PipelineRun:
    """A second click while a run is still pending/running gets back that
    same run rather than queueing a duplicate."""
    return await pipeline_runs_service.start_run(
        db, user_id=user_id, kind=_KIND, job_name="match_companies", job_args=(str(user_id),)
    )


async def get_match_run(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> MatchRunResult:
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None:
        raise _RUN_NOT_FOUND
    return await _result(db, run)


async def get_latest_match_run(db: AsyncSession, *, user_id: UUID) -> MatchRunResult:
    """The caller's most recent match run, so a page can follow one it did
    not start (the dashboard after onboarding)."""
    run = await pipeline_run_db.get_latest_run(db, user_id=user_id, kind=_KIND)
    if run is None:
        raise _RUN_NOT_FOUND
    return await _result(db, run)


async def _result(db: AsyncSession, run: PipelineRun) -> MatchRunResult:
    """Matches appear once save_matches has finished, before their research;
    each research step that saved its company adds to the researched list."""
    steps = await pipeline_step_db.list_steps(db, pipeline_run_id=run.id)
    matched: list[UUID] = []
    researched: list[UUID] = []
    checked, left_out = 0, []
    notes: list[str] = []
    discovered = False
    for step in steps:
        if step.status != "succeeded" or not step.output:
            continue
        if step.step_name == "discover_candidates":
            checked, left_out = _left_out(step.output)
            notes = _search_notes(step.output.get("search_warnings") or [])
            discovered = True
        if step.step_name == "save_matches":
            matched = [UUID(i) for i in step.output.get("saved_company_ids", [])]
        elif step.step_name == "research_candidate":
            researched += [UUID(i) for i in step.output.get("researched_company_ids", [])]
    return MatchRunResult.model_validate(run).model_copy(
        update={
            "matched_company_ids": matched,
            "researched_company_ids": researched,
            "checked": checked,
            "left_out": left_out,
            "notes": notes,
            "stage": _stage(run.status, discovered=discovered, saved=bool(matched)),
        }
    )


def _stage(status: str, *, discovered: bool, saved: bool) -> str:
    if status in ("completed", "failed"):
        return "done"
    if saved:
        return "researching"
    return "ranking" if discovered else "searching"


_SEARCHES_FAILED = re.compile(r"^(\d+) of (\d+) searches failed$")


def _search_notes(warnings: list[str]) -> list[str]:
    """Sourcing's search warnings in words for the user."""
    notes = []
    for warning in warnings:
        found = _SEARCHES_FAILED.match(warning)
        if found:
            failed, total = found.groups()
            notes.append(
                f"{failed} of {total} web searches did not answer, so this list may be missing "
                "companies. Try again in a few minutes."
            )
    return notes


# Step output keys (match_discovery.rank and sourcing's rejections) in plain words.
_LEFT_OUT_REASONS = {
    "fit.location": "not open where you can work",
    "fit.staff-level role": "wrong level for your experience",
    "fit.senior role": "wrong level for your experience",
    "fit.junior role": "wrong level for your experience",
    "fit.posted over 90 days ago": "posted over 90 days ago",
    "fit.none of the skills it asks for": "asks for skills you do not list",
    "fit.ruled out by your ratings": "ruled out by your ratings",
    "already_saved": "already in your companies",
    "sourcing.irrelevant": "not the role searched for",
    "sourcing.aggregator": "job board listings, not employers",
    "sourcing.board_unreadable": "its job board could not be read",
    "sourcing.closed": "posting had been taken down",
    "sourcing.no_matching_posting": "no open role like the one you want",
    "sourcing.proof_timeout": "took too long to check",
}
# Every other sourcing reason: no employer, board owner or domain could be shown.
_UNVERIFIED = "could not be verified as a real opening"
_OTHER_ROLE = "a different kind of role"


def _left_out(output: dict[str, Any]) -> tuple[int, list[LeftOut]]:
    counts: dict[str, int] = {}
    for key, count in (output.get("rejected") or {}).items():
        if not isinstance(count, int) or count <= 0:
            continue
        if key in _LEFT_OUT_REASONS:
            reason = _LEFT_OUT_REASONS[key]
        elif key.startswith("sourcing."):
            reason = _UNVERIFIED
        else:
            reason = _OTHER_ROLE
        counts[reason] = counts.get(reason, 0) + count
    kept = len(output.get("candidates") or [])
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return kept + sum(counts.values()), [LeftOut(reason=r, count=c) for r, c in ordered]


async def start_pipeline_step(
    db: AsyncSession, *, pipeline_run_id: UUID, step_name: str
) -> PipelineStep:
    """Pipeline nodes call this instead of app/db/pipeline_step.py directly -
    services/ is the boundary, pipelines/ never touches Postgres itself."""
    return await pipeline_step_db.start_step(
        db, pipeline_run_id=pipeline_run_id, step_name=step_name
    )


async def finish_pipeline_step(
    db: AsyncSession,
    *,
    step_id: UUID,
    status: str,
    output: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    await pipeline_step_db.finish_step(
        db, step_id=step_id, status=status, output=output, error=error
    )


async def list_existing_company_domains(db: AsyncSession, *, user_id: UUID) -> set[str]:
    return await companies_db.list_domains(db, user_id=user_id)
