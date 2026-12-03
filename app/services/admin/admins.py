from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.db.admin import admin_users, audit_events
from app.models.admin_user import AdminUser
from app.schemas.admin.admins import AdminItem, AdminListPage
from app.services.admin.auth import normalize_admin_email
from app.services.admin.pagination import decode_cursor, encode_cursor
from app.services.admin.slack_notify import notify


async def list_admins(db: AsyncSession, *, cursor: str | None, limit: int) -> AdminListPage:
    rows = await admin_users.list_page(
        db, before=decode_cursor(cursor) if cursor else None, limit=limit
    )
    page, has_more = rows[:limit], len(rows) > limit
    return AdminListPage(
        items=[AdminItem.model_validate(row) for row in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if has_more else None,
    )


async def invite(
    db: AsyncSession,
    *,
    actor: AdminActor,
    email: str,
    name: str | None,
    role: str,
    reason: AdminReason,
    note: str | None,
    request_id: str | None,
) -> AdminUser:
    normalized = normalize_admin_email(email)
    if await admin_users.get_by_email(db, email=normalized):
        raise AppError("admin_already_exists", "Administrator already exists.", status_code=409)
    row = await admin_users.create(
        db,
        email=normalized,
        name=(name or "").strip() or normalized,
        role=role,
        created_by=actor.user.id,
    )
    await audit_events.record(
        db,
        action=AdminAuditAction.ADMINS_INVITE,
        admin_user_id=actor.user.id,
        target_type="admin",
        target_id=str(row.id),
        reason=reason,
        note=note,
        request_id=request_id,
        details={"role": role},
    )
    await db.commit()
    await notify("Inroad admin action completed: admins.invite.")
    return row


async def update(
    db: AsyncSession,
    *,
    actor: AdminActor,
    admin_id: UUID,
    role: str | None,
    status: str | None,
    reason: AdminReason,
    note: str | None,
    request_id: str | None,
) -> AdminUser:
    rows = await admin_users.lock_all(db)
    row = next((item for item in rows if item.id == admin_id), None)
    if row is None:
        raise AppError("admin_not_found", "Administrator was not found.", status_code=404)
    new_role, new_status = role or row.role, status or row.status
    removing_owner = (
        row.role == "owner"
        and row.status == "active"
        and (new_role != "owner" or new_status != "active")
    )
    active_owners = sum(item.role == "owner" and item.status == "active" for item in rows)
    if removing_owner and active_owners <= 1:
        raise AppError(
            "last_owner_required",
            "The last active owner cannot be disabled or demoted.",
            status_code=409,
        )
    before = {"role": row.role, "status": row.status}
    after = {"role": new_role, "status": new_status}
    if before == after:
        raise AppError("admin_no_change", "Role and status are unchanged.", status_code=409)
    row.role, row.status = new_role, new_status
    await admin_users.revoke_sessions(db, admin_user_id=row.id)
    await audit_events.record(
        db,
        action=AdminAuditAction.ADMINS_UPDATE,
        admin_user_id=actor.user.id,
        target_type="admin",
        target_id=str(row.id),
        reason=reason,
        note=note,
        request_id=request_id,
        details={"before": before, "after": after},
    )
    await db.commit()
    await notify("Inroad admin action completed: admins.update.")
    return row
