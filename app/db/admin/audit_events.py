from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome, AdminReason
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser
from app.models.user import User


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
    email_admin_user_id: UUID | None,
    email_target_user_id: UUID | None,
    email_filter_active: bool,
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
    if email_filter_active:
        email_matches = []
        if email_admin_user_id is not None:
            email_matches.append(AdminAuditEvent.admin_user_id == email_admin_user_id)
        if email_target_user_id is not None:
            email_matches.append(AdminAuditEvent.target_user_id == email_target_user_id)
        if not email_matches:
            return []
        statement = statement.where(or_(*email_matches))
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


async def resolve_email_ids(db: AsyncSession, *, email: str) -> tuple[UUID | None, UUID | None]:
    """Resolve an exact email without adding PII to immutable audit records."""
    admin_user_id = await db.scalar(select(AdminUser.id).where(AdminUser.email == email))
    target_user_id = await db.scalar(select(User.id).where(User.email == email))
    return admin_user_id, target_user_id


async def email_labels(
    db: AsyncSession,
    *,
    admin_user_ids: set[UUID],
    target_user_ids: set[UUID],
) -> tuple[dict[UUID, str], dict[UUID, str]]:
    admins = (
        dict(
            (
                await db.execute(
                    select(AdminUser.id, AdminUser.email).where(AdminUser.id.in_(admin_user_ids))
                )
            ).all()
        )
        if admin_user_ids
        else {}
    )
    users = (
        dict(
            (
                await db.execute(select(User.id, User.email).where(User.id.in_(target_user_ids)))
            ).all()
        )
        if target_user_ids
        else {}
    )
    return admins, users
