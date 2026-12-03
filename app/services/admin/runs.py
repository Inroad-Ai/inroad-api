from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.db.admin import audit_events
from app.db.admin import runs as runs_db
from app.schemas.admin.runs import (
    AdminFailureItem,
    AdminFailurePage,
    AdminPipelineStep,
    AdminRunDetail,
    AdminRunItem,
    AdminRunPage,
)
from app.services.admin import research_diagnostics
from app.services.admin.pagination import decode_cursor, encode_cursor

_NOT_FOUND = AppError("admin_run_not_found", "Run was not found", status_code=404)


def _out(row: RowMapping) -> AdminRunItem:
    """The row holds explicit, safe columns only (see db/admin/runs.py)."""
    return AdminRunItem.model_validate(dict(row))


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
    user_email: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    cursor: str | None,
    limit: int,
) -> AdminRunPage:
    resolved_user_id = user_id
    if user_email is not None:
        resolved_user_id = await runs_db.get_user_id_by_email(db, email=user_email)

    rows = (
        await runs_db.list_page(
            db,
            kind=kind,
            status=status,
            user_id=resolved_user_id,
            created_from=created_from,
            created_to=created_to,
            before=decode_cursor(cursor) if cursor else None,
            limit=limit,
        )
        if user_email is None or resolved_user_id is not None
        else []
    )
    page, extra = rows[:limit], len(rows) > limit
    await _audit(
        db,
        actor=actor,
        action=AdminAuditAction.RUNS_VIEW,
        request_id=request_id,
        operation="list",
        target_user_id=resolved_user_id,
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
        user_email=None,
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
    diagnostics = research_diagnostics.from_raw_response(research.raw_response)
    await research_diagnostics.attach_sourcing_run(diagnostics)
    return AdminRunDetail(
        id=research.id,
        source="research",
        user_id=research.user_id,
        kind="research",
        status="partial" if research.partial else "completed",
        created_at=research.created_at,
        partial=research.partial,
        company_id=research.company_id,
        company_domain=diagnostics.domain,
        elapsed_ms=research.elapsed_ms,
        from_cache=research.from_cache,
        research=diagnostics,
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
