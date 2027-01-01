"""Admin-session cryptography, separate from ordinary user authentication."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt

from app.core.settings import settings

ADMIN_SESSION_TTL = timedelta(hours=8)
ADMIN_LOGIN_CODE_TTL = timedelta(seconds=60)
ADMIN_AUDIENCE = "inroad-admin"
ADMIN_SESSION_TYPE = "admin_session"
ADMIN_LOGIN_METADATA_AUDIENCE = "inroad-admin-api"
ADMIN_LOGIN_METADATA_TYPE = "admin_login_metadata"


def create_admin_login_code() -> str:
    """Return a one-time code generated from exactly 32 random bytes."""
    return secrets.token_urlsafe(32)


def browser_digest(browser_key: str) -> str:
    """What the admin app sends to start a sign-in: SHA-256 of the key it keeps in a cookie."""
    return hashlib.sha256(browser_key.encode()).hexdigest()


def login_code_hash(code: str, digest: str) -> str:
    """What is stored for a login code. Only the browser holding the key behind
    `digest` can name the stored row again."""
    return hashlib.sha256(f"{code}.{digest}".encode()).hexdigest()


def create_admin_session_token(*, admin_user_id: UUID, session_id: UUID) -> tuple[str, datetime]:
    now = datetime.now(UTC)
    expires_at = now + ADMIN_SESSION_TTL
    token = jwt.encode(
        {
            "sub": str(admin_user_id),
            "sid": str(session_id),
            "aud": ADMIN_AUDIENCE,
            "type": ADMIN_SESSION_TYPE,
            "iat": now,
            "exp": expires_at,
        },
        settings.admin_jwt_secret,
        algorithm="HS256",
    )
    return token, expires_at


def decode_admin_session_token(token: str) -> dict[str, Any]:
    """Verify all claims which prevent a user token being used as admin."""
    claims = jwt.decode(
        token,
        settings.admin_jwt_secret,
        algorithms=["HS256"],
        audience=ADMIN_AUDIENCE,
        options={"require": ["sub", "sid", "aud", "type", "iat", "exp"]},
    )
    if claims.get("type") != ADMIN_SESSION_TYPE:
        raise jwt.InvalidTokenError("wrong token type")
    try:
        UUID(str(claims["sub"]))
        UUID(str(claims["sid"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise jwt.InvalidTokenError("invalid admin session identity") from exc
    return claims


def decode_login_metadata(token: str) -> str:
    """Return browser metadata signed by the trusted Next.js server.

    The exchange endpoint's direct peer is Next.js, so its socket address
    and user agent identify the server rather than the administrator's
    browser. Raw forwarding headers are not trusted.
    """
    claims = jwt.decode(
        token,
        settings.admin_jwt_secret,
        algorithms=["HS256"],
        audience=ADMIN_LOGIN_METADATA_AUDIENCE,
        options={"require": ["aud", "type", "exp"]},
    )
    if claims.get("type") != ADMIN_LOGIN_METADATA_TYPE:
        raise jwt.InvalidTokenError("wrong metadata token type")
    user_agent = claims.get("user_agent")
    if not isinstance(user_agent, str) or not user_agent:
        raise jwt.InvalidTokenError("missing browser user agent")
    return user_agent[:300]
