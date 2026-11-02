"""Audited, transactional account actions for the private admin API."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.db.admin import audit_events
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.services.admin.slack_notify import notify


async def _notify(action: AdminAuditAction) -> None:
    """Best-effort alert after the database transaction is durable.

    The durable audit record contains identities; Slack receives only the
    action category, never an account identifier, email, note, or PII.
    """
    await notify(f"Inroad admin action completed: {action.value}.")


async def _user(db: AsyncSession, user_id: UUID) -> User:
    row = await db.get(User, user_id)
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
    result = await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    await _record(
        db,
        actor=actor,
        action=AdminAuditAction.USERS_FORCE_LOGOUT,
        user_id=user_id,
        reason=reason,
        note=note,
        request_id=request_id,
        details={"revoked_refresh_tokens": int(result.rowcount or 0)},
    )
    await db.commit()
    await _notify(AdminAuditAction.USERS_FORCE_LOGOUT)


async def mark_verified(
    db: AsyncSession,
    *,
    actor: AdminActor,
    user_id: UUID,
    reason: AdminReason,
    note: str | None,
    request_id: str | None,
) -> None:
    user = await _user(db, user_id)
    await db.execute(
        update(User).where(User.id == user_id).values(email_verified_at=datetime.now(UTC))
    )
    await _record(
        db,
        actor=actor,
        action=AdminAuditAction.USERS_MARK_VERIFIED,
        user_id=user_id,
        reason=reason,
        note=note,
        request_id=request_id,
        details={
            "before": {"email_verified": user.email_verified},
            "after": {"email_verified": True},
        },
    )
    await db.commit()
    await _notify(AdminAuditAction.USERS_MARK_VERIFIED)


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
    await db.execute(
        update(User).where(User.id == user_id).values(disabled_at=now if disabled else None)
    )
    if disabled:
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
    await _record(
        db,
        actor=actor,
        action=AdminAuditAction.USERS_DISABLE if disabled else AdminAuditAction.USERS_ENABLE,
        user_id=user_id,
        reason=reason,
        note=note,
        request_id=request_id,
        details={
            "before": {"disabled": user.disabled_at is not None},
            "after": {"disabled": disabled},
        },
    )
    await db.commit()
    await _notify(AdminAuditAction.USERS_DISABLE if disabled else AdminAuditAction.USERS_ENABLE)
