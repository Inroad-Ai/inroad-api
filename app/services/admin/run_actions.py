"""Audited retry and cancel for pipeline runs."""

from __future__ import annotations

from contextlib import suppress
from uuid import UUID

from arq.jobs import Job
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.db.admin import audit_events
from app.db.admin import runs as runs_db
from app.db.admin import users as users_db
from app.models.pipeline_run import PipelineRun
from app.services.admin.slack_notify import notify

# arq waits forever by default, which would hold the admin request open.
_ABORT_WAIT_SECONDS = 2.0
_NOT_FOUND = AppError("admin_run_not_found", "Run was not found", status_code=404)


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
    retry = await runs_db.add_retry(db, original=original)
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
        args: tuple[str | int, ...]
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
    user = await users_db.get_user(db, user_id=run.user_id)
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
        await Job(
            f"pipeline:{cancelled.id}", get_arq_pool(), _queue_name=settings.arq_queue_name
        ).abort(timeout=_ABORT_WAIT_SECONDS)
    await notify("Inroad admin action completed: runs.cancel.")
    return cancelled
