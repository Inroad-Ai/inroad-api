from __future__ import annotations

from contextlib import suppress
from datetime import datetime
from uuid import UUID

from arq.jobs import Job
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.db.admin import audit_events
from app.db.admin import runs as runs_db
from app.models.pipeline_run import PipelineRun
from app.models.user import User
from app.schemas.admin.runs import (
    AdminFailureItem,
    AdminFailurePage,
    AdminPipelineStep,
    AdminRunDetail,
    AdminRunItem,
    AdminRunPage,
)
from app.services.admin.pagination import decode_cursor, encode_cursor
from app.services.admin.slack_notify import notify

_NOT_FOUND = AppError("admin_run_not_found", "Run was not found", status_code=404)


def _out(row: object) -> AdminRunItem:
    data = row  # SQLAlchemy RowMapping with explicit, safe columns only.
    return AdminRunItem(
        id=data["id"],  # type: ignore[index]
        source=data["source"],  # type: ignore[index]
        user_id=data["user_id"],  # type: ignore[index]
        kind=data["kind"],  # type: ignore[index]
        status=data["status"],  # type: ignore[index]
        created_at=data["created_at"],  # type: ignore[index]
        started_at=data["started_at"],  # type: ignore[index]
        finished_at=data["finished_at"],  # type: ignore[index]
        error_code=data["error_code"],  # type: ignore[index]
        error=data["error"],  # type: ignore[index]
        partial=data["partial"],  # type: ignore[index]
        company_id=data["company_id"],  # type: ignore[index]
        company_domain=data["company_domain"],  # type: ignore[index]
    )


async def _audit(
    db: AsyncSession,
    *,
    actor: AdminActor,
    action: AdminAuditAction,
    request_id: str | None,
    operation: str,
    target_user_id: UUID | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
) -> None:
    await audit_events.record(
        db,
        action=action,
        admin_user_id=actor.user.id,
        target_user_id=target_user_id,
        target_type=target_type,
        target_id=target_id,
        details={"operation": operation},
        request_id=request_id,
    )


async def list_runs(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    kind: str | None,
    status: str | None,
    user_id: UUID | None,
    created_from: datetime | None,
    created_to: datetime | None,
    cursor: str | None,
    limit: int,
) -> AdminRunPage:
    rows = await runs_db.list_page(
        db,
        kind=kind,
        status=status,
        user_id=user_id,
        created_from=created_from,
        created_to=created_to,
        before=decode_cursor(cursor) if cursor else None,
        limit=limit,
    )
    page, extra = rows[:limit], len(rows) > limit
    await _audit(
        db,
        actor=actor,
        action=AdminAuditAction.RUNS_VIEW,
        request_id=request_id,
        operation="list",
        target_user_id=user_id,
    )
    await db.commit()
    return AdminRunPage(
        items=[_out(row) for row in page],
        next_cursor=encode_cursor(page[-1]["created_at"], page[-1]["id"])
        if extra and page
        else None,
    )


async def list_user_runs(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    request_id: str | None,
    cursor: str | None,
    limit: int,
) -> AdminRunPage:
    return await list_runs(
        db,
        actor=actor,
        request_id=request_id,
        kind=None,
        status=None,
        user_id=user_id,
        created_from=None,
        created_to=None,
        cursor=cursor,
        limit=limit,
    )


async def get_run(
    db: AsyncSession, *, actor: AdminActor, run_id: UUID, request_id: str | None
) -> AdminRunDetail:
    pipeline = await runs_db.get_pipeline_run(db, run_id=run_id)
    if pipeline is not None:
        steps = await runs_db.list_steps(db, pipeline_run_id=run_id)
        await _audit(
            db,
            actor=actor,
            action=AdminAuditAction.RUNS_VIEW,
            request_id=request_id,
            operation="detail",
            target_user_id=pipeline.user_id,
            target_type="run",
            target_id=str(pipeline.id),
        )
        await db.commit()
        return AdminRunDetail(
            id=pipeline.id,
            source="pipeline",
            user_id=pipeline.user_id,
            kind=pipeline.kind,
            status=pipeline.status,
            created_at=pipeline.created_at,
            started_at=pipeline.started_at,
            finished_at=pipeline.finished_at,
            error_code=pipeline.error_code,
            error=pipeline.error,
            pipeline_steps=[
                AdminPipelineStep(
                    id=row.id,
                    step_name=row.step_name,
                    status=row.status,
                    error=row.error,
                    started_at=row.started_at,
                    finished_at=row.finished_at,
                )
                for row in steps
            ],
        )
    research = await runs_db.get_research_run(db, run_id=run_id)
    if research is None:
        raise _NOT_FOUND
    await _audit(
        db,
        actor=actor,
        action=AdminAuditAction.RUNS_VIEW,
        request_id=request_id,
        operation="detail",
        target_user_id=research.user_id,
        target_type="run",
        target_id=str(research.id),
    )
    await db.commit()
    return AdminRunDetail(
        id=research.id,
        source="research",
        user_id=research.user_id,
        kind="research",
        status="partial" if research.partial else "completed",
        created_at=research.created_at,
        partial=research.partial,
        company_id=research.company_id,
        elapsed_ms=research.elapsed_ms,
        from_cache=research.from_cache,
    )


async def list_failures(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, cursor: str | None, limit: int
) -> AdminFailurePage:
    rows = await runs_db.list_page(
        db,
        kind=None,
        status=None,
        user_id=None,
        created_from=None,
        created_to=None,
        before=decode_cursor(cursor) if cursor else None,
        limit=limit,
        failures_only=True,
    )
    page, extra = rows[:limit], len(rows) > limit
    await _audit(
        db,
        actor=actor,
        action=AdminAuditAction.FAILURES_VIEW,
        request_id=request_id,
        operation="list",
    )
    await db.commit()
    return AdminFailurePage(
        items=[AdminFailureItem(**_out(row).model_dump()) for row in page],
        next_cursor=encode_cursor(page[-1]["created_at"], page[-1]["id"])
        if extra and page
        else None,
    )


async def retry_run(
    db: AsyncSession,
    *,
    actor: AdminActor,
    run_id: UUID,
    reason: AdminReason,
    note: str | None,
    request_id: str | None,
) -> PipelineRun:
    original = await runs_db.get_pipeline_run(db, run_id=run_id)
    if original is None:
        raise _NOT_FOUND
    if original.status in {"pending", "running"}:
        raise AppError("admin_run_active", "A running job cannot be retried.", status_code=409)
    retry = PipelineRun(
        user_id=original.user_id,
        kind=original.kind,
        params=original.params,
        status="pending",
    )
    db.add(retry)
    await db.flush()
    await audit_events.record(
        db,
        action=AdminAuditAction.RUNS_RETRY,
        admin_user_id=actor.user.id,
        target_user_id=original.user_id,
        target_type="run",
        target_id=str(retry.id),
        reason=reason,
        note=note,
        request_id=request_id,
        details={"retried_from": str(original.id)},
    )
    await db.commit()

    if retry.kind == "company_match":
        job_name = "match_companies"
        args = (str(retry.id), str(retry.user_id))
    elif retry.kind == "outreach_draft":
        params = retry.params or {}
        person_id = params.get("person_id")
        sequence_index = params.get("sequence_index", 0)
        if not person_id:
            retry.status = "failed"
            retry.error_code = "invalid_retry_params"
            retry.error = "The original run cannot be retried."
            await db.commit()
            raise AppError("invalid_retry_params", retry.error, status_code=409)
        job_name = "draft_outreach_job"
        args = (str(retry.id), str(retry.user_id), str(person_id), int(sequence_index))
    else:
        raise AppError("admin_run_not_retryable", "This run cannot be retried.", status_code=409)
    try:
        await get_arq_pool().enqueue_job(job_name, *args, _job_id=f"pipeline:{retry.id}")
    except Exception:
        retry.status = "failed"
        retry.error_code = "queue_unavailable"
        retry.error = "Background work is unavailable."
        await db.commit()
        raise AppError("queue_unavailable", retry.error, status_code=503) from None
    await notify("Inroad admin action completed: runs.retry.")
    return retry


async def cancel_run(
    db: AsyncSession,
    *,
    actor: AdminActor,
    run_id: UUID,
    reason: AdminReason,
    note: str | None,
    confirm: str,
    request_id: str | None,
) -> PipelineRun:
    run = await runs_db.get_pipeline_run(db, run_id=run_id)
    if run is None:
        raise _NOT_FOUND
    user = await db.get(User, run.user_id)
    if user is None:
        raise _NOT_FOUND
    if confirm != user.email:
        raise AppError(
            "confirmation_mismatch", "Type the user's email to confirm.", status_code=422
        )
    cancelled = await pipeline_run_db.cancel_run(db, run_id=run.id)
    if cancelled is None:
        raise AppError(
            "admin_run_not_active",
            "Only a pending or running run can be cancelled.",
            status_code=409,
        )
    await audit_events.record(
        db,
        action=AdminAuditAction.RUNS_CANCEL,
        admin_user_id=actor.user.id,
        target_user_id=cancelled.user_id,
        target_type="run",
        target_id=str(cancelled.id),
        reason=reason,
        note=note,
        request_id=request_id,
        details={"error_code": "cancelled_by_admin"},
    )
    await db.commit()
    # The status transition is authoritative and prevents a late worker from
    # completing the run. Abort only stops unnecessary in-flight work.
    with suppress(Exception):
        await Job(f"pipeline:{cancelled.id}", get_arq_pool()).abort()
    await notify("Inroad admin action completed: runs.cancel.")
    return cancelled
