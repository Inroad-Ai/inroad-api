"""Admin Google sign-in and session lifecycle, isolated from user auth."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome
from app.core.admin_security import (
    ADMIN_LOGIN_CODE_TTL,
    ADMIN_SESSION_TTL,
    browser_digest,
    create_admin_login_code,
    create_admin_session_token,
    login_code_hash,
)
from app.core.errors import AppError
from app.db.admin import admin_sessions, admin_users, audit_events, login_codes
from app.models.admin_user import AdminUser

_INVALID_LOGIN_CODE = AppError(
    "invalid_admin_login_code", "Admin sign-in code is invalid or expired", status_code=401
)


@dataclass(frozen=True)
class ActiveAdminSession:
    """The validated server-side state needed by an authenticated route."""

    user: AdminUser
    expires_at: datetime


def normalize_admin_email(email: str) -> str:
    return email.strip().lower()


async def issue_login_code(
    db: AsyncSession, *, email: str, digest: str, request_id: str | None = None
) -> str:
    """Create a single-use code only for a pre-provisioned active admin, tied to
    the browser that started the sign-in."""
    admin = await admin_users.get_by_email(db, email=normalize_admin_email(email))
    if admin is None or admin.status != "active":
        await audit_events.record(
            db,
            action=AdminAuditAction.LOGIN_REFUSED,
            outcome=AdminAuditOutcome.REFUSED,
            request_id=request_id,
        )
        await db.commit()
        raise AppError(
            "admin_not_allowed",
            "This Google account is not an approved administrator",
            status_code=403,
        )

    code = create_admin_login_code()
    await login_codes.create(
        db,
        admin_user_id=admin.id,
        code_hash=login_code_hash(code, digest),
        expires_at=datetime.now(UTC) + ADMIN_LOGIN_CODE_TTL,
    )
    await audit_events.record(
        db,
        admin_user_id=admin.id,
        action=AdminAuditAction.LOGIN_CODE_ISSUED,
        request_id=request_id,
    )
    await db.commit()
    return code


async def exchange_login_code(
    db: AsyncSession,
    *,
    code: str,
    browser_key: str,
    user_agent: str,
    request_id: str | None = None,
) -> tuple[str, datetime, AdminUser]:
    # Another browser's key finds no row, so the code is not spent.
    row = await login_codes.consume(
        db, code_hash=login_code_hash(code, browser_digest(browser_key))
    )
    if row is None:
        await db.rollback()
        raise _INVALID_LOGIN_CODE

    admin = await admin_users.get_by_id(db, admin_user_id=row.admin_user_id)
    if admin is None or admin.status != "active":
        await db.rollback()
        raise _INVALID_LOGIN_CODE

    expires_at = datetime.now(UTC) + ADMIN_SESSION_TTL
    session = await admin_sessions.create(
        db,
        admin_user_id=admin.id,
        expires_at=expires_at,
        user_agent=user_agent,
    )
    token, token_expires_at = create_admin_session_token(
        admin_user_id=admin.id, session_id=session.id
    )
    await audit_events.record(
        db,
        admin_user_id=admin.id,
        action=AdminAuditAction.LOGIN_SUCCEEDED,
        request_id=request_id,
    )
    admin.last_login_at = datetime.now(UTC)
    await db.commit()
    return token, token_expires_at, admin


async def get_active_session(
    db: AsyncSession, *, admin_user_id: UUID, session_id: UUID
) -> ActiveAdminSession | None:
    """Load the actor through the admin-only data-access boundary."""
    session = await admin_sessions.get_by_id(db, session_id=session_id)
    user = await admin_users.get_by_id(db, admin_user_id=admin_user_id)
    if (
        session is None
        or session.admin_user_id != admin_user_id
        or session.revoked_at is not None
        or session.expires_at < datetime.now(UTC)
        or user is None
        or user.status != "active"
    ):
        return None
    return ActiveAdminSession(user=user, expires_at=session.expires_at)


async def logout(
    db: AsyncSession,
    *,
    admin_user_id: UUID,
    session_id: UUID,
    request_id: str | None = None,
) -> None:
    session = await admin_sessions.get_by_id(db, session_id=session_id)
    if session is None or session.admin_user_id != admin_user_id:
        raise AppError(
            "invalid_admin_session", "Admin session is invalid or expired", status_code=401
        )
    await admin_sessions.revoke(db, session=session)
    await audit_events.record(
        db,
        admin_user_id=admin_user_id,
        action=AdminAuditAction.LOGOUT,
        request_id=request_id,
    )
    await db.commit()
