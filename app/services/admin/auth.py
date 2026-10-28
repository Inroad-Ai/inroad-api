"""Admin Google sign-in and session lifecycle, isolated from user auth."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome
from app.core.admin_security import (
    ADMIN_LOGIN_CODE_TTL,
    ADMIN_SESSION_TTL,
    create_admin_login_code,
    create_admin_session_token,
)
from app.core.errors import AppError
from app.core.security import hash_opaque_token
from app.core.settings import settings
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


async def issue_login_code(db: AsyncSession, *, email: str, request_id: str | None = None) -> str:
    """Create a single-use code only for a pre-provisioned active admin."""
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
        code_hash=hash_opaque_token(code),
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


def hash_ip_address(ip_address: str) -> str:
    """Store a keyed one-way IP fingerprint, never a raw client IP."""
    return sha256(f"{settings.admin_jwt_secret}:{ip_address}".encode()).hexdigest()


async def exchange_login_code(
    db: AsyncSession,
    *,
    code: str,
    ip_address: str,
    user_agent: str,
    request_id: str | None = None,
) -> tuple[str, datetime, AdminUser]:
    row = await login_codes.consume(db, code_hash=hash_opaque_token(code))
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
        ip_hash=hash_ip_address(ip_address),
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
