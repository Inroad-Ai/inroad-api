"""Auth dependency for every authenticated route: verifies our own HS256
access tokens against JWT_SECRET."""

from __future__ import annotations

from uuid import UUID

import jwt
from fastapi import Header, Request

from app.core.errors import AppError
from app.core.security import decode_access_token

_READS = frozenset({"GET", "HEAD", "OPTIONS"})
_INVALID_TOKEN = AppError("invalid_token", "Access token is invalid or expired", status_code=401)


async def require_user_id(
    request: Request,
    authorization: str | None = Header(default=None),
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
    # Here, so a new route is covered without having to remember a limit.
    if request.method not in _READS:
        # Imported here: rate_limit imports this module for limit_by_user.
        from app.core.rate_limit import enforce
        from app.core.rate_limit_policies import WRITE_PER_USER

        await enforce(WRITE_PER_USER, str(user_id))
    return user_id
