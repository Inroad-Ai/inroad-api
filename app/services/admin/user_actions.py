"""Audited, transactional account actions for the private admin API."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.db.admin import audit_events
from app.db.admin import users as users_db
from app.models.user import User
from app.services.admin.slack_notify import notify


async def _notify(action: AdminAuditAction) -> None:
    """Best-effort alert after the database transaction is durable.

    The durable audit record contains identities; Slack receives only the
    action category, never an account identifier, email, note, or PII.
    """
    await notify(f"Inroad admin action completed: {action.value}.")


async def _user(db: AsyncSession, user_id: UUID) -> User:
    row = await users_db.get_user(db, user_id=user_id)
    if row is None:
        raise AppError("admin_user_not_found", "User was not found.", status_code=404)
    return row


async def _record(
    db: AsyncSession,
    *,
    actor: AdminActor,
    action: AdminAuditAction,
    user_id: UUID,
    reason: AdminReason,
    note: str | None,
    request_id: str | None,
    details: dict,
) -> None:
    await audit_events.record(
        db,
        action=action,
        admin_user_id=actor.user.id,
        target_user_id=user_id,
        target_type="user",
        target_id=str(user_id),
        reason=reason,
        note=note,
        request_id=request_id,
        details=details,
    )


async def force_logout(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    reason: AdminReason,
    note: str | None,
    request_id: str | None,
) -> None:
    await _user(db, user_id)
    revoked = await users_db.revoke_refresh_tokens(db, user_id=user_id, at=datetime.now(UTC))
    await _record(
        db,
        actor=actor,
        action=AdminAuditAction.USERS_FORCE_LOGOUT,
        user_id=user_id,
        reason=reason,
        note=note,
        request_id=request_id,
        details={"revoked_refresh_tokens": revoked},
    )
    await db.commit()
    await _notify(AdminAuditAction.USERS_FORCE_LOGOUT)


async def set_disabled(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    disabled: bool,
    reason: AdminReason,
    note: str | None,
    confirm: str | None,
    request_id: str | None,
) -> None:
    user = await _user(db, user_id)
    if disabled and confirm != user.email:
        raise AppError(
            "confirmation_mismatch", "Type the user's email to confirm.", status_code=422
        )
    now = datetime.now(UTC)
    was_disabled = user.disabled_at is not None
    await users_db.set_disabled_at(db, user_id=user_id, at=now if disabled else None)
    if disabled:
        await users_db.revoke_refresh_tokens(db, user_id=user_id, at=now)
    await _record(
        db,
        actor=actor,
        action=AdminAuditAction.USERS_DISABLE if disabled else AdminAuditAction.USERS_ENABLE,
        user_id=user_id,
        reason=reason,
        note=note,
        request_id=request_id,
        details={
            "before": {"disabled": was_disabled},
            "after": {"disabled": disabled},
        },
    )
    await db.commit()
    await _notify(AdminAuditAction.USERS_DISABLE if disabled else AdminAuditAction.USERS_ENABLE)
