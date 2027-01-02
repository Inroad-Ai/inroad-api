from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome, AdminReason
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser


async def record(
    db: AsyncSession,
    *,
    action: AdminAuditAction,
    admin_user_id: UUID | None = None,
    target_user_id: UUID | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    reason: AdminReason | None = None,
    note: str | None = None,
    outcome: AdminAuditOutcome = AdminAuditOutcome.SUCCEEDED,
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> AdminAuditEvent:
    """Append exactly one audit event to the caller's transaction.

    This helper intentionally has no update or delete counterpart.
    """
    if not isinstance(action, AdminAuditAction):
        raise ValueError("admin audit action must be an AdminAuditAction")
    if not isinstance(outcome, AdminAuditOutcome):
        raise ValueError("admin audit outcome must be an AdminAuditOutcome")
    if reason is not None and not isinstance(reason, AdminReason):
        raise ValueError("admin audit reason must be an AdminReason")
    row = AdminAuditEvent(
        admin_user_id=admin_user_id,
        target_user_id=target_user_id,
        target_type=target_type,
        target_id=target_id,
        action=action.value,
        reason=reason.value if reason is not None else None,
        note=note,
        outcome=outcome.value,
        details=details or {},
        request_id=request_id,
    )
    db.add(row)
    await db.flush()
    return row


async def list_page(
    db: AsyncSession,
    *,
    admin_user_id: UUID | None,
    action: str | None,
    target_user_id: UUID | None,
    request_id: str | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[AdminAuditEvent]:
    """Read immutable audit records; update/delete helpers intentionally do not exist."""
    statement = select(AdminAuditEvent)
    if admin_user_id is not None:
        statement = statement.where(AdminAuditEvent.admin_user_id == admin_user_id)
    if action:
        statement = statement.where(AdminAuditEvent.action == action)
    if target_user_id:
        statement = statement.where(AdminAuditEvent.target_user_id == target_user_id)
    if request_id:
        statement = statement.where(AdminAuditEvent.request_id == request_id)
    if before:
        statement = statement.where(
            or_(
                AdminAuditEvent.created_at < before[0],
                (AdminAuditEvent.created_at == before[0]) & (AdminAuditEvent.id < before[1]),
            )
        )
    statement = statement.order_by(
        AdminAuditEvent.created_at.desc(), AdminAuditEvent.id.desc()
    ).limit(limit + 1)
    return list((await db.scalars(statement)).all())


async def admin_emails(db: AsyncSession, admin_user_ids: set[UUID]) -> dict[UUID, str]:
    if not admin_user_ids:
        return {}
    rows = await db.execute(
        select(AdminUser.id, AdminUser.email).where(AdminUser.id.in_(admin_user_ids))
    )
    return {admin_id: email for admin_id, email in rows}
