from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin_permission, require_admin_write
from app.core.admin_permissions import AdminPermission
from app.db.session import get_db
from app.schemas.admin.runs import AdminRunPage
from app.schemas.admin.users import (
    AdminCompanyPage,
    AdminConnectionPage,
    AdminLLMAssignmentPage,
    AdminNotificationPage,
    AdminOutreachPage,
    AdminPersonPage,
    AdminProfileOut,
    AdminUserActionIn,
    AdminUserDetail,
    AdminUserListPage,
    RevealUserFieldIn,
    RevealUserFieldOut,
)
from app.services.admin import runs as runs_service
from app.services.admin import user_actions
from app.services.admin import users as users_service

router = APIRouter(prefix="/admin/users", tags=["admin-users"])
_read = require_admin_permission(AdminPermission.USERS_READ)
_reveal = require_admin_permission(AdminPermission.USERS_REVEAL_PII)
_force_logout = require_admin_permission(AdminPermission.USERS_FORCE_LOGOUT)
_mark_verified = require_admin_permission(AdminPermission.USERS_MARK_VERIFIED)
_disable = require_admin_permission(AdminPermission.USERS_DISABLE)
_enable = require_admin_permission(AdminPermission.USERS_ENABLE)


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.get("", response_model=AdminUserListPage)
async def list_users(
    request: Request,
    q: str | None = Query(default=None, min_length=1, max_length=320),
    status: str | None = Query(default=None, pattern="^(active|disabled|unverified)$"),
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminUserListPage:
    return await users_service.list_users(
        db,
        actor=actor,
        request_id=_request_id(request),
        query=q,
        status=status,
        created_from=created_from,
        created_to=created_to,
        cursor=cursor,
        limit=limit,
    )


@router.get("/{user_id}", response_model=AdminUserDetail)
async def user_detail(
    request: Request,
    user_id: UUID,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminUserDetail:
    return await users_service.get_user_detail(
        db, actor=actor, user_id=user_id, request_id=_request_id(request)
    )


@router.get("/{user_id}/profile", response_model=AdminProfileOut)
async def profile(
    request: Request,
    user_id: UUID,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminProfileOut:
    return await users_service.get_profile(
        db, actor=actor, user_id=user_id, request_id=_request_id(request)
    )


@router.get("/{user_id}/companies", response_model=AdminCompanyPage)
async def companies(
    request: Request,
    user_id: UUID,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminCompanyPage:
    return await users_service.get_companies(
        db,
        actor=actor,
        user_id=user_id,
        request_id=_request_id(request),
        cursor=cursor,
        limit=limit,
    )


@router.get("/{user_id}/people", response_model=AdminPersonPage)
async def people(
    request: Request,
    user_id: UUID,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminPersonPage:
    return await users_service.get_people(
        db,
        actor=actor,
        user_id=user_id,
        request_id=_request_id(request),
        cursor=cursor,
        limit=limit,
    )


@router.get("/{user_id}/outreach", response_model=AdminOutreachPage)
async def outreach(
    request: Request,
    user_id: UUID,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminOutreachPage:
    return await users_service.get_outreach(
        db,
        actor=actor,
        user_id=user_id,
        request_id=_request_id(request),
        cursor=cursor,
        limit=limit,
    )


@router.get("/{user_id}/runs", response_model=AdminRunPage)
async def runs(
    request: Request,
    user_id: UUID,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminRunPage:
    return await runs_service.list_user_runs(
        db,
        actor=actor,
        user_id=user_id,
        request_id=_request_id(request),
        cursor=cursor,
        limit=limit,
    )


@router.get("/{user_id}/connections", response_model=AdminConnectionPage)
async def connections(
    request: Request,
    user_id: UUID,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminConnectionPage:
    return await users_service.get_connections(
        db,
        actor=actor,
        user_id=user_id,
        request_id=_request_id(request),
        cursor=cursor,
        limit=limit,
    )


@router.get("/{user_id}/llm", response_model=AdminLLMAssignmentPage)
async def llm(
    request: Request,
    user_id: UUID,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminLLMAssignmentPage:
    return await users_service.get_llm_assignments(
        db,
        actor=actor,
        user_id=user_id,
        request_id=_request_id(request),
        cursor=cursor,
        limit=limit,
    )


@router.get("/{user_id}/notifications", response_model=AdminNotificationPage)
async def notifications(
    request: Request,
    user_id: UUID,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AdminNotificationPage:
    return await users_service.get_notifications(
        db,
        actor=actor,
        user_id=user_id,
        request_id=_request_id(request),
        cursor=cursor,
        limit=limit,
    )


@router.post("/{user_id}/reveal", response_model=RevealUserFieldOut)
async def reveal(
    request: Request,
    user_id: UUID,
    body: RevealUserFieldIn,
    actor: AdminActor = Depends(_reveal),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> RevealUserFieldOut:
    return await users_service.reveal(
        db, actor=actor, user_id=user_id, body=body, request_id=_request_id(request)
    )


@router.post("/{user_id}/force-logout", status_code=204)
async def force_logout(
    request: Request,
    user_id: UUID,
    body: AdminUserActionIn,
    actor: AdminActor = Depends(_force_logout),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> None:
    await user_actions.force_logout(
        db,
        actor=actor,
        user_id=user_id,
        reason=body.reason,
        note=body.note,
        request_id=_request_id(request),
    )


@router.post("/{user_id}/mark-verified", status_code=204)
async def mark_verified(
    request: Request,
    user_id: UUID,
    body: AdminUserActionIn,
    actor: AdminActor = Depends(_mark_verified),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> None:
    await user_actions.mark_verified(
        db,
        actor=actor,
        user_id=user_id,
        reason=body.reason,
        note=body.note,
        request_id=_request_id(request),
    )


@router.post("/{user_id}/disable", status_code=204)
async def disable(
    request: Request,
    user_id: UUID,
    body: AdminUserActionIn,
    actor: AdminActor = Depends(_disable),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> None:
    await user_actions.set_disabled(
        db,
        actor=actor,
        user_id=user_id,
        disabled=True,
        reason=body.reason,
        note=body.note,
        confirm=body.confirm,
        request_id=_request_id(request),
    )


@router.post("/{user_id}/enable", status_code=204)
async def enable(
    request: Request,
    user_id: UUID,
    body: AdminUserActionIn,
    actor: AdminActor = Depends(_enable),
    _: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> None:
    await user_actions.set_disabled(
        db,
        actor=actor,
        user_id=user_id,
        disabled=False,
        reason=body.reason,
        note=body.note,
        confirm=None,
        request_id=_request_id(request),
    )
