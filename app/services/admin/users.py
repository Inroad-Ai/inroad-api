"""Administrator user read views. Values are returned in full; every read is audited."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.db.admin import audit_events
from app.db.admin import users as users_db
from app.models.user import User
from app.schemas.admin.users import (
    AdminProfileOut,
    AdminUserDetail,
    AdminUserListItem,
    AdminUserListPage,
)
from app.services.admin.pagination import decode_cursor, encode_cursor

_USER_NOT_FOUND = AppError("admin_user_not_found", "User was not found", status_code=404)


async def audit_view(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    target_user_id: UUID | None = None,
    operation: str,
) -> None:
    await audit_events.record(
        db,
        action=AdminAuditAction.USERS_VIEW,
        admin_user_id=actor.user.id,
        target_user_id=target_user_id,
        target_type="user" if target_user_id else None,
        target_id=str(target_user_id) if target_user_id else None,
        details={"operation": operation},
        request_id=request_id,
    )


def _list_item(row: User) -> AdminUserListItem:
    status: Literal["active", "disabled", "unverified"]
    if row.disabled_at is not None:
        status = "disabled"
    elif row.email_verified:
        status = "active"
    else:
        status = "unverified"
    return AdminUserListItem(
        id=row.id,
        email=row.email,
        status=status,
        created_at=row.created_at,
    )


async def list_users(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    query: str | None,
    status: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    cursor: str | None,
    limit: int,
) -> AdminUserListPage:
    rows = await users_db.list_users_page(
        db,
        query=query,
        status=status,
        created_from=created_from,
        created_to=created_to,
        before=decode_cursor(cursor) if cursor else None,
        limit=limit,
    )
    page, extra = rows[:limit], len(rows) > limit
    await audit_view(db, actor=actor, request_id=request_id, operation="list")
    await db.commit()
    return AdminUserListPage(
        items=[_list_item(row) for row in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if extra and page else None,
    )


async def require_user(db: AsyncSession, user_id: UUID) -> User:
    row = await users_db.get_user(db, user_id=user_id)
    if row is None:
        raise _USER_NOT_FOUND
    return row


async def get_user_detail(
    db: AsyncSession, *, actor: AdminActor, user_id: UUID, request_id: str | None
) -> AdminUserDetail:
    row = await require_user(db, user_id)
    company_count, people_count, outreach_count, run_count = await users_db.user_counts(
        db, user_id=user_id
    )
    last_activity_at = await users_db.last_user_activity_at(db, user_id=user_id)
    await audit_view(
        db, actor=actor, request_id=request_id, target_user_id=user_id, operation="detail"
    )
    await db.commit()
    return AdminUserDetail(
        id=row.id,
        email=row.email,
        created_at=row.created_at,
        email_verified=row.email_verified,
        disabled=row.disabled_at is not None,
        last_activity_at=last_activity_at,
        company_count=company_count,
        people_count=people_count,
        outreach_count=outreach_count,
        run_count=run_count,
    )


async def get_profile(
    db: AsyncSession, *, actor: AdminActor, user_id: UUID, request_id: str | None
) -> AdminProfileOut:
    await require_user(db, user_id)
    row = await users_db.get_profile(db, user_id=user_id)
    await audit_view(
        db, actor=actor, request_id=request_id, target_user_id=user_id, operation="profile"
    )
    await db.commit()
    if row is None:
        return AdminProfileOut(target_roles=[], work_preference=[], has_resume=False)
    return AdminProfileOut(
        first_name=row.first_name,
        last_name=row.last_name,
        email=row.email,
        phone=row.phone,
        location=row.location,
        target_roles=list(row.target_roles),
        work_preference=list(row.work_preference),
        has_resume=row.resume_parsed_json is not None,
        resume=row.resume_parsed_json,
    )
