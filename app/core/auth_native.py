"""Auth dependency for /api/v2 routes. Verifies our own HS256 tokens against
JWT_SECRET; core/auth.py does the Supabase-era equivalent until those routes
migrate."""

from __future__ import annotations

from typing import Optional
from uuid import UUID

import jwt
from fastapi import Header, Request

from app.core.errors import AppError
from app.core.security import decode_access_token

_INVALID_TOKEN = AppError(
    "invalid_token", "Access token is invalid or expired", status_code=401
)


async def require_user_id(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> UUID:
    if authorization is None:
        raise AppError("missing_token", "Missing Authorization header", status_code=401)

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise AppError("invalid_token", "Invalid Authorization header", status_code=401)

    try:
        claims = decode_access_token(token)
    except jwt.PyJWTError as exc:
        raise _INVALID_TOKEN from exc

    if claims.get("type") != "access":
        raise _INVALID_TOKEN

    try:
        user_id = UUID(claims["sub"])
    except (KeyError, ValueError) as exc:
        raise _INVALID_TOKEN from exc

    request.state.user_id = str(user_id)
    return user_id
