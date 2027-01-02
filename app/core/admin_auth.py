"""FastAPI dependencies for the private administrator API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import jwt
from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_permissions import AdminPermission, has_permission
from app.core.admin_security import decode_admin_session_token
from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db.session import get_db
from app.models.admin_user import AdminUser
from app.services.admin import auth as admin_auth_service

_INVALID_ADMIN_SESSION = AppError(
    "invalid_admin_session", "Admin session is invalid or expired", status_code=401
)


@dataclass(frozen=True)
class AdminActor:
    user: AdminUser
    session_id: UUID
    session_expires_at: datetime


async def require_admin(
    request: Request,
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> AdminActor:
    """Verify an admin token and its server-side, revocable session record."""
    if authorization is None:
        raise _INVALID_ADMIN_SESSION
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _INVALID_ADMIN_SESSION
    try:
        claims = decode_admin_session_token(token)
        admin_user_id = UUID(claims["sub"])
        session_id = UUID(claims["sid"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise _INVALID_ADMIN_SESSION from exc

    active_session = await admin_auth_service.get_active_session(
        db, admin_user_id=admin_user_id, session_id=session_id
    )
    if active_session is None:
        raise _INVALID_ADMIN_SESSION

    request.state.admin_user_id = str(admin_user_id)
    request.state.admin_session_id = str(session_id)
    return AdminActor(
        user=active_session.user,
        session_id=session_id,
        session_expires_at=active_session.expires_at,
    )


async def _record_denied(request: Request, actor: AdminActor, permission: AdminPermission) -> None:
    """Denied attempts are audited in their own transaction: the request's own
    session rolls back with the error."""
    from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome
    from app.db.admin import audit_events
    from app.db.session import async_session_factory

    async with async_session_factory() as db:
        await audit_events.record(
            db,
            action=AdminAuditAction.PERMISSION_DENIED,
            admin_user_id=actor.user.id,
            outcome=AdminAuditOutcome.REFUSED,
            details={"permission": permission.value, "path": request.url.path},
            request_id=getattr(request.state, "request_id", None),
        )
        await db.commit()


def require_admin_permission(permission: AdminPermission):
    async def dependency(
        request: Request, actor: AdminActor = Depends(require_admin)
    ) -> AdminActor:
        if not has_permission(actor.user.role, permission):
            await _record_denied(request, actor, permission)
            raise AppError(
                "admin_permission_denied", "You do not have access to this", status_code=403
            )
        return actor

    # Kept on the dependency itself so the route-policy test can
    # prove that every non-auth admin route declares a central permission.
    # This is metadata only; authorization remains enforced at request time.
    dependency.admin_permission = permission  # type: ignore[attr-defined]
    return dependency


async def require_admin_write(actor: AdminActor = Depends(require_admin)) -> AdminActor:
    """Redis fixed-window guard for every state-changing admin route."""
    window_seconds = 600
    bucket = int(datetime.now().timestamp() // window_seconds)
    key = f"inroad:admin:writes:{actor.user.id}:{bucket}"
    redis = get_arq_pool()
    count = int(await redis.incr(key))
    if count == 1:
        await redis.expire(key, window_seconds)
    if count > 30:
        raise AppError(
            "admin_write_rate_limited", "Too many admin actions. Try again later.", status_code=429
        )
    return actor
