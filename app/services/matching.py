"""Business logic for the company-match run: starting one (reusing an
active run rather than queueing a second for the same click) and reading
one back with its result."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import settings
from app.db import companies as companies_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.db.pipeline_run import ANY_GOAL, GoalScope
from app.goals import runs as goal_runs
from app.journeys.job_seeker import service as job_seeker_service
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.schemas.job_match import Widen, WidenOption
from app.schemas.pipeline import (
    LeftOut,
    MatchRunListResponse,
    MatchRunResult,
    Nudge,
    RunStep,
)
from app.services import agents_client, match_fit, match_rescore, match_widen
from app.services.match_notes import search_notes

logger = logging.getLogger(__name__)

_KIND = "company_match"
_RUN_NOT_FOUND = AppError("match_run_not_found", "Match run not found", status_code=404)


async def start_match_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, widen: list[Widen] | None = None
) -> PipelineRun:
    """A second click while a run is still pending/running gets back that
    same run rather than queueing a duplicate. `widen` loosens this run only."""
    await job_seeker_service.refresh_if_default(db, user_id=user_id, goal_id=goal_id)
    # The new jobs are ranked beside the old ones, so those must be up to date.
    await match_rescore.request(user_id, goal_id)
    if not widen:
        return await goal_runs.start_goal_run(db, user_id=user_id, goal_id=goal_id, kind=_KIND)
    active = await pipeline_run_db.find_active_run(db, user_id=user_id, goal_id=goal_id, kind=_KIND)
    if active is not None:
        return active
    return await goal_runs.start_goal_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=_KIND,
        params={match_widen.PARAM: [option.value for option in widen]},
    )


async def start_first_match(db: AsyncSession, *, user_id: UUID) -> None:
    """The first scan, started when the profile is first saved. It must never
    fail the save: if the queue is down the browser's own start (or a retry)
    still works, so this only logs."""
    if not settings.match_start_on_profile_save:
        return
    try:
        goal = await job_seeker_service.default_goal(db, user_id=user_id)
        await start_match_run(db, user_id=user_id, goal_id=goal.id)
    except Exception:  # noqa: BLE001 - the profile is saved; the scan is a bonus
        logger.warning("first match scan was not started for user %s", user_id, exc_info=True)


async def get_match_run(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, goal_id: GoalScope = ANY_GOAL
) -> MatchRunResult:
    run = await pipeline_run_db.get_pipeline_run(
        db, user_id=user_id, run_id=run_id, goal_id=goal_id
    )
    if run is None:
        raise _RUN_NOT_FOUND
    return await _result(db, run)


async def get_latest_match_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> MatchRunResult:
    """The goal's most recent match run, so a page can follow one it did
    not start (the dashboard after onboarding)."""
    run = await pipeline_run_db.get_latest_run(db, user_id=user_id, goal_id=goal_id, kind=_KIND)
    if run is None:
        raise _RUN_NOT_FOUND
    result = await _result(db, run)
    if result.stage == "done" and not result.matched_company_ids:
        # A failed or empty newest run must not hide an earlier run's matches.
        result.last_with_matches = await pipeline_run_db.latest_run_id_with_matches(
            db, user_id=user_id, goal_id=goal_id, kind=_KIND, excluding=run.id
        )
    if run.handed_off_to and run.status == "running" and agents_client.available():
        try:
            steps = await agents_client.plan_steps(user_id=user_id, run_id=run.id)
            result.steps = [RunStep.model_validate(s) for s in steps]
        except AppError:  # the steps are a view; the run reads without them
            logger.warning("match run steps not readable")
    return result


async def stop_match_run(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, goal_id: UUID
) -> MatchRunResult:
    """Ends the search and keeps the jobs it has saved. Stopping one that
    already ended changes nothing."""
    run = await pipeline_run_db.get_pipeline_run(
        db, user_id=user_id, run_id=run_id, goal_id=goal_id
    )
    if run is None or run.kind != _KIND:
        raise _RUN_NOT_FOUND
    await pipeline_run_db.mark_stopped(db, user_id=user_id, run_id=run_id)
    await db.refresh(run)
    return await _result(db, run)


async def list_match_runs(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, limit: int
) -> MatchRunListResponse:
    runs = await pipeline_run_db.list_runs(
        db, user_id=user_id, goal_id=goal_id, kind=_KIND, limit=limit
    )
    return MatchRunListResponse(items=[await _result(db, run) for run in runs])


async def record_saved(db: AsyncSession, *, run_id: UUID, company_ids: list[UUID]) -> None:
    """Adds matches to the run's save_matches step, which _result reads: for jobs
    saved while the search runs, and for agents, which may save in several calls."""
    step = await pipeline_step_db.get_latest_step(
        db, pipeline_run_id=run_id, step_name="save_matches"
    )
    if step is None:
        step = await pipeline_step_db.start_step(
            db, pipeline_run_id=run_id, step_name="save_matches"
        )
    earlier = list((step.output or {}).get("saved_company_ids") or [])
    merged = list(dict.fromkeys([*earlier, *(str(i) for i in company_ids)]))
    await pipeline_step_db.finish_step(
        db, step_id=step.id, status="succeeded", output={"saved_company_ids": merged}
    )


async def _result(db: AsyncSession, run: PipelineRun) -> MatchRunResult:
    """Matches appear as the search saves them, before their research;
    each research step that saved its company adds to the researched list."""
    steps = await pipeline_step_db.list_steps(db, pipeline_run_id=run.id)
    matched: list[UUID] = []
    swapped_in: list[UUID] = []
    swapped_out: set[UUID] = set()
    researched: list[UUID] = []
    checked, left_out = 0, []
    notes: list[str] = []
    suggestions: list[str] = []
    nudges: list[Nudge] = []
    widen_options: list[WidenOption] = []
    discovered = False
    searching = False
    for step in steps:
        if step.step_name == "discover_candidates" and step.status == "started":
            searching = True
        if step.status != "succeeded" or not step.output:
            continue
        if step.step_name == "discover_candidates":
            checked, left_out = _left_out(step.output)
            notes = search_notes(step.output.get("search_warnings") or [])
            suggestions = list(step.output.get("suggestions") or [])
            nudges = [Nudge.model_validate(n) for n in step.output.get("nudges") or []]
            widen_options = [
                WidenOption.model_validate(o) for o in step.output.get("widen_options") or []
            ]
            discovered = True
        if step.step_name == "save_matches":
            # The final save puts its best first; those shown before it stay after them.
            ids = [UUID(i) for i in step.output.get("saved_company_ids", [])]
            matched = list(dict.fromkeys([*ids, *matched]))
        elif step.step_name == "research_candidate":
            researched += [UUID(i) for i in step.output.get("researched_company_ids", [])]
            if step.output.get("replaces") and step.output.get("company_id"):
                swapped_out.add(UUID(step.output["replaces"]))
                swapped_in.append(UUID(step.output["company_id"]))
    saved = [i for i in dict.fromkeys([*matched, *swapped_in]) if i not in swapped_out]
    # A site that was only checked is kept in the list, but it is not a new job.
    leads = await companies_db.without_opening(db, user_id=run.user_id, company_ids=saved)
    matched = [i for i in saved if i not in leads]
    return MatchRunResult.model_validate(run).model_copy(
        update={
            "matched_company_ids": matched,
            "researched_company_ids": researched,
            "checked": checked,
            "left_out": left_out,
            "notes": notes,
            "suggestions": suggestions,
            "nudges": nudges,
            "widen_options": widen_options,
            "widened": match_widen.asked(run.params),
            "stage": _stage(
                run.status, searching=searching, discovered=discovered, saved=bool(saved)
            ),
        }
    )


def _stage(status: str, *, searching: bool, discovered: bool, saved: bool) -> str:
    if status in ("completed", "failed"):
        return "done"
    if searching:
        return "searching"
    if saved:
        return "researching"
    return "ranking" if discovered else "searching"


# Step output keys (match_discovery.rank and sourcing's rejections) in plain words.
# Each is (singular, plural), written to read after the count: "1 listing ...".
_LEVEL = (
    "listing is the wrong level for your experience",
    "listings are the wrong level for your experience",
)
_LEFT_OUT_REASONS = {
    "fit.location": (
        "listing is not open where you can work",
        "listings are not open where you can work",
    ),
    f"fit.{match_fit.OTHER_CITY}": (
        "listing is in person in another city",
        "listings are in person in another city",
    ),
    "fit.staff-level role": _LEVEL,
    "fit.senior role": _LEVEL,
    "fit.junior role": _LEVEL,
    "fit.posted over 90 days ago": (
        "listing was posted over 90 days ago",
        "listings were posted over 90 days ago",
    ),
    "fit.none of the skills it asks for": (
        "listing asks for skills you do not list",
        "listings ask for skills you do not list",
    ),
    "fit.weak fit": (
        "listing was only a weak match for your role and skills",
        "listings were only weak matches for your role and skills",
    ),
    "fit.ruled out by your ratings": (
        "listing was ruled out by your ratings",
        "listings were ruled out by your ratings",
    ),
    "already_saved": (
        "company is already in your companies",
        "companies are already in your companies",
    ),
    "sourcing.irrelevant": (
        "listing was not for the role searched",
        "listings were not for the role searched",
    ),
    "sourcing.aggregator": (
        "listing was a job board, not an employer",
        "listings were job boards, not employers",
    ),
    "sourcing.board_unreadable": ("job board could not be read", "job boards could not be read"),
    "sourcing.closed": ("posting had been taken down", "postings had been taken down"),
    "sourcing.no_matching_posting": (
        "company has no open role like the one you want",
        "companies have no open role like the one you want",
    ),
    "sourcing.proof_timeout": ("opening took too long to check", "openings took too long to check"),
}
# Every other sourcing reason: no employer, board owner or domain could be shown.
_UNVERIFIED = ("opening could not be verified", "openings could not be verified")
_OTHER_ROLE = ("listing is a different kind of role", "listings are a different kind of role")


def _left_out(output: dict[str, Any]) -> tuple[int, list[LeftOut]]:
    counts: dict[tuple[str, str], int] = {}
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
    items = [(forms[0] if n == 1 else forms[1], n) for forms, n in counts.items()]
    kept = len(output.get("candidates") or []) + len(output.get("spare_candidates") or [])
    ordered = sorted(items, key=lambda item: (-item[1], item[0]))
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


async def list_existing_company_domains(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> set[str]:
    return await companies_db.list_domains(db, user_id=user_id, goal_id=goal_id)
