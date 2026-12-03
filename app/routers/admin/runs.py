from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import EmailStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission, require_admin_write
from app.core.admin_permissions import AdminPermission
from app.db.session import get_db
from app.schemas.admin.runs import (
    AdminFailurePage,
    AdminRunActionIn,
    AdminRunActionOut,
    AdminRunCancelIn,
    AdminRunDetail,
    AdminRunPage,
)
from app.services.admin import run_actions
from app.services.admin import runs as runs_service

router = APIRouter(prefix="/admin", tags=["admin-runs"])
_read = require_admin_permission(AdminPermission.RUNS_READ)
_retry = require_admin_permission(AdminPermission.RUNS_RETRY)
_cancel = require_admin_permission(AdminPermission.RUNS_CANCEL)


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.get("/runs", response_model=AdminRunPage)
async def list_runs(
    request: Request,
    kind: str | None = None,
    status: str | None = None,
    user_email: EmailStr | None = Query(default=None, max_length=320),
    created_from: datetime | None = Query(default=None, alias="from"),
    created_to: datetime | None = Query(default=None, alias="to"),
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminRunPage:
    return await runs_service.list_runs(
        db,
        actor=actor,
        request_id=_request_id(request),
        kind=kind,
        status=status,
        user_id=None,
        user_email=str(user_email) if user_email is not None else None,
        created_from=created_from,
        created_to=created_to,
        cursor=cursor,
        limit=limit,
    )


@router.get("/runs/{run_id}", response_model=AdminRunDetail)
async def run_detail(
    request: Request,
    run_id: UUID,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminRunDetail:
    return await runs_service.get_run(
        db, actor=actor, run_id=run_id, request_id=_request_id(request)
    )


@router.get("/failures", response_model=AdminFailurePage)
async def failures(
    request: Request,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminFailurePage:
    return await runs_service.list_failures(
        db, actor=actor, request_id=_request_id(request), cursor=cursor, limit=limit
    )


@router.post(
    "/runs/{run_id}/retry",
    response_model=AdminRunActionOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_run(
    request: Request,
    run_id: UUID,
    body: AdminRunActionIn,
    actor: AdminActor = Depends(_retry),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminRunActionOut:
    retry = await run_actions.retry_run(
        db,
        actor=actor,
        run_id=run_id,
        reason=body.reason,
        note=body.note,
        request_id=_request_id(request),
    )
    return AdminRunActionOut(run_id=retry.id, status=retry.status)


@router.post("/runs/{run_id}/cancel", response_model=AdminRunActionOut)
async def cancel_run(
    request: Request,
    run_id: UUID,
    body: AdminRunCancelIn,
    actor: AdminActor = Depends(_cancel),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AdminRunActionOut:
    run = await run_actions.cancel_run(
        db,
        actor=actor,
        run_id=run_id,
        reason=body.reason,
        note=body.note,
        confirm=body.confirm,
        request_id=_request_id(request),
    )
    return AdminRunActionOut(run_id=run.id, status=run.status)
