"""Runs, steps, evidence, failure groups, job runs and the safe retry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel import peers
from app.admin_panel.access import decode_cursor, encode_cursor, window
from app.admin_panel.models import AdminOperation, JobRun
from app.admin_panel.run_output import input_note, run_input, run_output
from app.admin_panel.schemas import (
    EvidenceRef,
    FailureGroup,
    FailureGroups,
    JobFailureGroup,
    JobRunRow,
    JobsResponse,
    JobSummary,
    OperationResponse,
    RelatedRun,
    RunDetail,
    RunEvidence,
    RunListItem,
    RunsPage,
    RunStep,
    Window,
)
from app.core.errors import AppError
from app.journeys.registry import job_for
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep

# Runs that never send a message. Drafting is left out: an account in
# automatic sending mode may send what a draft run produces.
RETRYABLE_KINDS = frozenset(
    {
        "company_match",
        "meet_people_find",
        "job_people_find",
        "founder_customers",
        "founder_product_read",
    }
)
_URL_KEYS = ("url", "source_url", "matched_role_url", "careers_url", "homepage_url", "link")


def _ms(start: datetime | None, end: datetime | None) -> int | None:
    return int((end - start).total_seconds() * 1000) if start and end else None


def _counts(output: Any) -> dict[str, int]:
    if not isinstance(output, dict):
        return {}
    counts: dict[str, int] = {}
    for key, value in output.items():
        if isinstance(value, list):
            counts[key] = len(value)
        elif isinstance(value, bool):
            continue
        elif isinstance(value, int):
            counts[key] = value
    return counts


def outcome(run: PipelineRun, steps: list[PipelineStep] | None = None) -> str:
    if run.status == "running":
        return "running"
    if run.status == "pending":
        return "waiting"
    if run.status == "failed":
        return "failed"
    if steps:
        last = _counts(steps[-1].output)
        if last and all(value == 0 for value in last.values()):
            return "no_results"
    return "succeeded"


def to_item(run: PipelineRun, steps: list[PipelineStep] | None = None) -> RunListItem:
    return RunListItem(
        id=run.id,
        user_id=run.user_id,
        goal_id=run.goal_id,
        kind=run.kind,
        status=run.status,
        outcome=outcome(run, steps),
        subject=run.subject,
        error_code=run.error_code,
        handed_off_to=run.handed_off_to,
        created_at=run.created_at,
        enqueued_at=run.enqueued_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        duration_ms=_ms(run.started_at, run.finished_at),
    )


async def page(
    db: AsyncSession,
    *,
    user_id: UUID | None,
    goal_id: UUID | None,
    kind: str | None,
    status: str | None,
    error_code: str | None,
    days: int | None,
    cursor: str | None,
    limit: int,
) -> RunsPage:
    start, end = window(days) if days else (None, None)
    rows = await panel_db.runs_page(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=kind,
        status=status,
        error_code=error_code,
        start=start,
        end=end,
        before=decode_cursor(cursor),
        limit=limit,
    )
    steps = await panel_db.steps_for_runs(
        db, [run.id for run in rows[:limit] if run.status == "completed"]
    )
    items = [to_item(run, steps.get(run.id)) for run in rows[:limit]]
    next_cursor = (
        encode_cursor(rows[limit - 1].created_at, rows[limit - 1].id) if len(rows) > limit else None
    )
    return RunsPage(items=items, next_cursor=next_cursor)


async def retry_block(db: AsyncSession, run: PipelineRun) -> str | None:
    if run.kind not in RETRYABLE_KINDS:
        return "This kind of run is not on the safe retry list."
    if run.status != "failed":
        return "Only a failed run can be retried."
    if run.goal_id is None:
        return "Only goal runs can be retried here."
    if await panel_db.users_disabled(db, run.user_id):
        return "The account is disabled."
    goal = await panel_db.get_goal(db, run.user_id, run.goal_id)
    if goal is None or goal.status != "active":
        return "The goal is not active; the person resumes it."
    if job_for(goal.journey, run.kind) is None:
        return "This goal can no longer run this kind."
    return None


async def detail(db: AsyncSession, run_id: UUID) -> RunDetail:
    run = await panel_db.get_run(db, run_id)
    if run is None:
        raise AppError("run_not_found", "Run not found", status_code=404)
    steps = await panel_db.steps(db, run.id)
    goal = await panel_db.get_goal(db, run.user_id, run.goal_id) if run.goal_id else None
    related = []
    for other in await panel_db.neighbour_runs(db, run):
        relation = "same_goal_before" if other.created_at < run.created_at else "same_goal_after"
        related.append(
            RelatedRun(
                id=other.id,
                kind=other.kind,
                status=other.status,
                relation=relation,
                created_at=other.created_at,
            )
        )
    blocked = await retry_block(db, run)
    agent_job = (run.params or {}).get("agent_job_id") if run.handed_off_to else None
    return RunDetail(
        run=to_item(run, steps),
        input=run_input(run, goal),
        input_note=input_note(run, goal),
        output=await run_output(db, run, steps),
        journey=goal.journey if goal else None,
        error=(run.error or None) and run.error[:500],
        params_keys=sorted((run.params or {}).keys()),
        steps=[
            RunStep(
                id=step.id,
                name=step.step_name,
                status=step.status,
                error=(step.error or None) and step.error[:500],
                started_at=step.started_at,
                finished_at=step.finished_at,
                duration_ms=_ms(step.started_at, step.finished_at),
                output_keys=sorted(step.output.keys()) if isinstance(step.output, dict) else [],
                output_counts=_counts(step.output),
            )
            for step in steps
        ],
        related=related,
        agent_job_id=str(agent_job) if agent_job else None,
        retryable=blocked is None,
        retry_blocked_reason=blocked,
    )


def _walk(value: Any, found: list[dict[str, Any]], depth: int = 0) -> None:
    if depth > 6 or len(found) >= 200:
        return
    if isinstance(value, dict):
        if any(isinstance(value.get(key), str) for key in _URL_KEYS) or "errors" in value:
            found.append(value)
        for item in value.values():
            _walk(item, found, depth + 1)
    elif isinstance(value, list):
        for item in value[:50]:
            _walk(item, found, depth + 1)


async def evidence(db: AsyncSession, run_id: UUID) -> RunEvidence:
    run = await panel_db.get_run(db, run_id)
    if run is None:
        raise AppError("run_not_found", "Run not found", status_code=404)
    sources: list[EvidenceRef] = []
    checks: list[EvidenceRef] = []
    seen: set[str] = set()
    for step in await panel_db.steps(db, run.id):
        found: list[dict[str, Any]] = []
        _walk(step.output, found)
        for item in found:
            url = next((item[k] for k in _URL_KEYS if isinstance(item.get(k), str)), None)
            label = str(item.get("domain") or item.get("title") or item.get("name") or url or "")
            if url and url not in seen:
                seen.add(url)
                sources.append(
                    EvidenceRef(
                        kind=step.step_name,
                        label=label[:200],
                        url=url[:500],
                        fetched_at=step.finished_at,
                        check=None,
                    )
                )
            errors = item.get("errors")
            if isinstance(errors, dict):
                for part, message in errors.items():
                    if message:
                        checks.append(
                            EvidenceRef(
                                kind=step.step_name,
                                label=f"{label} {part}".strip()[:200],
                                url=None,
                                fetched_at=step.finished_at,
                                check=str(message)[:300],
                            )
                        )
        if step.status == "failed":
            checks.append(
                EvidenceRef(
                    kind=step.step_name,
                    label="step failed",
                    url=None,
                    fetched_at=step.finished_at,
                    check=(step.error or "failed")[:300],
                )
            )
    start = run.started_at or run.created_at
    end = (run.finished_at or datetime.now(UTC)) + timedelta(seconds=5)
    jobs = await panel_db.job_runs_between(db, start - timedelta(seconds=5), end, _jobs_for(run))
    return RunEvidence(
        run_id=run.id,
        sources=sources[:100],
        checks=checks[:100],
        related_jobs=[job_row(job) for job in jobs],
    )


def _jobs_for(run: PipelineRun) -> list[str]:
    names = {"complete_company_research", "dispatch_pending_runs"}
    if run.goal_id is not None:
        for journey in ("job_seeker", "founder", "meet_people"):
            job = job_for(journey, run.kind)
            if job:
                names.add(job)
    return sorted(names)


async def failures(db: AsyncSession, days: int) -> FailureGroups:
    start, end = window(days)
    groups = [
        FailureGroup(
            kind=row[0],
            error_code=row[1],
            count=int(row[2]),
            users=int(row[3]),
            first_seen=row[4],
            last_seen=row[5],
            sample_run_ids=list(row[6])[:5],
        )
        for row in await panel_db.failure_groups(db, start, end)
    ]
    jobs = [
        JobFailureGroup(function=row[0], count=int(row[1]), last_seen=row[2], last_error=row[3])
        for row in await panel_db.job_failure_groups(db, start)
    ]
    return FailureGroups(
        window=Window(days=days, start=start, end=end), groups=groups, job_failures=jobs
    )


def job_row(job: JobRun) -> JobRunRow:
    return JobRunRow(
        id=job.id,
        service=job.service,
        function=job.function,
        job_id=job.job_id,
        job_try=job.job_try,
        is_cron=job.is_cron,
        status=job.status,
        enqueued_at=job.enqueued_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        duration_ms=_ms(job.started_at, job.finished_at),
        error=job.error,
        summary=job.summary,
    )


async def jobs(
    db: AsyncSession,
    *,
    days: int,
    function: str | None,
    status: str | None,
    limit: int,
    is_cron: bool | None = None,
) -> JobsResponse:
    start, end = window(days)
    summaries = [
        JobSummary(
            service=row[0],
            function=row[1],
            is_cron=bool(row[2]),
            runs=int(row[3]),
            failed=int(row[4]),
            last_started_at=row[5],
            last_status=row[6],
            last_success_at=row[7],
            last_error=row[8],
        )
        for row in await panel_db.job_summaries(db, start, is_cron)
    ]
    recent = await panel_db.job_runs_page(
        db, function=function, status=status, before=None, limit=limit, is_cron=is_cron
    )
    peer_states = []
    params: dict[str, Any] = {"days": days}
    if is_cron is not None:  # httpx would send None as an empty value, which is refused
        params["is_cron"] = is_cron
    for service in ("inroad-sourcing", "inroad-intelligence"):
        body, state = await peers.call(service, "GET", "/admin/v1/jobs", params=params)
        peer_states.append(state)
        for item in (body or {}).get("jobs", []):
            if is_cron is None or item.get("is_cron") is is_cron:
                summaries.append(JobSummary.model_validate(item))
        for item in (body or {}).get("recent", [])[:limit]:
            if is_cron is None or item.get("is_cron") is is_cron:
                recent.append(JobRunRow.model_validate(item))  # type: ignore[arg-type]
    rows = [job_row(job) if isinstance(job, JobRun) else job for job in recent]
    rows.sort(key=lambda row: row.started_at, reverse=True)
    return JobsResponse(
        window=Window(days=days, start=start, end=end),
        jobs=summaries,
        recent=rows[:limit],
        peers=peer_states,
    )


def operation_out(row: AdminOperation) -> OperationResponse:
    return OperationResponse(
        id=row.id,
        kind=row.kind,
        status=row.status,  # type: ignore[arg-type]
        target_type=row.target_type,
        target_id=row.target_id,
        progress=row.progress or {},
        result=row.result,
        safe_error=row.safe_error,
        audit_event_id=row.audit_event_id,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )
