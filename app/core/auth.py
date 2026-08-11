"""Supabase JWT verification, against the project JWKS rather than a shared secret."""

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
    """None when unauthenticated, so optional-auth routes can use it too."""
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
    """Returns the raw token, not the claims: db/ forwards it to PostgREST,
    which is what RLS evaluates auth.uid() against."""
    token = _parse_bearer(authorization)
    claims = verify_supabase_jwt(token)
    request.state.user_id = claims.get("sub")
    return token


@dataclass
class AuthContext:
    token: str
    user_id: str


async def require_auth_context(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> AuthContext:
    token = _parse_bearer(authorization)
    claims = verify_supabase_jwt(token)
    user_id = claims.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Token missing subject claim")
    request.state.user_id = user_id
    return AuthContext(token=token, user_id=user_id)
