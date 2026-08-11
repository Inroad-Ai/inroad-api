"""Supabase JWT verification.

Verifies against the project's JWKS endpoint (asymmetric signing keys, the
Supabase default) rather than a shared HS256 secret, so the backend never
needs to hold a signing secret of its own - only the project URL, which is
already public in the frontend bundle.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Optional

import jwt
from fastapi import Header, HTTPException, Request

from app.core.config import settings


@lru_cache(maxsize=1)
def _jwks_client() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"{settings.supabase_url}/auth/v1/.well-known/jwks.json")


def verify_supabase_jwt(token: str) -> dict[str, Any]:
    """Decode and verify a Supabase-issued JWT, returning its claims.

    Raises HTTPException(401) if the token is missing, malformed, expired, or
    signed by a key that isn't in the project's JWKS.
    """
    try:
        signing_key = _jwks_client().get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["ES256", "RS256"],
            audience=settings.supabase_jwt_audience,
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired token") from exc


def _parse_bearer(authorization: Optional[str]) -> str:
    if authorization is None:
        raise HTTPException(status_code=401, detail="Missing Authorization header")

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Invalid Authorization header")

    return token


async def get_current_user_id(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> Optional[str]:
    """FastAPI dependency: verify the caller's bearer token, return their user id.

    Returns None when no Authorization header is present, so a route that
    doesn't require auth can still depend on this for optional identity.
    """
    if authorization is None:
        return None

    claims = verify_supabase_jwt(_parse_bearer(authorization))
    user_id = claims.get("sub")
    request.state.user_id = user_id
    return user_id


async def require_bearer_token(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> str:
    """FastAPI dependency for routes that require an authenticated caller.

    Verifies the token once, then returns the raw bearer token rather than
    the decoded claims: routes that read Postgres via PostgREST forward this
    token as-is, since it's what RLS evaluates auth.uid() against - the
    verification here doesn't gate that access, PostgREST re-checks the
    token itself. What it buys: a fast local 401 instead of a round trip for
    a garbage token, and request.state.user_id gets set from the same decode
    so RequestLoggingMiddleware can log who made the call.
    """
    token = _parse_bearer(authorization)
    claims = verify_supabase_jwt(token)
    request.state.user_id = claims.get("sub")
    return token


@dataclass
class AuthContext:
    """A verified caller: the raw bearer token (forwarded to PostgREST so RLS
    evaluates auth.uid() against it) plus the user id decoded from the same
    token, for services that filter explicitly rather than relying on RLS
    alone."""

    token: str
    user_id: str


async def require_auth_context(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> AuthContext:
    """FastAPI dependency for routes that need both the forwardable token and
    the caller's user id in one verification pass."""
    token = _parse_bearer(authorization)
    claims = verify_supabase_jwt(token)
    user_id = claims.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Token missing subject claim")
    request.state.user_id = user_id
    return AuthContext(token=token, user_id=user_id)
