"""Supabase JWT verification.

Not wired into any route yet - no endpoint in this service currently requires
a caller identity. The shape here is what a route would depend on once one
does: `Depends(get_current_user_id)`, which populates `request.state.user_id`
for core.logging's request middleware to pick up.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import Header, HTTPException, Request


def verify_supabase_jwt(token: str) -> dict[str, Any]:
    """Decode and verify a Supabase-issued JWT, returning its claims.

    Raises HTTPException(401) if the token is missing, malformed or expired.

    Stub: no route calls this yet, so there is no SUPABASE_JWT_SECRET / JWKS
    URL in config to verify against. Wire that up in app/core/config.py
    (Settings.supabase_jwt_secret or a JWKS endpoint) before using this for
    real.
    """
    raise NotImplementedError("Supabase JWT verification is not wired up yet")


async def get_current_user_id(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> Optional[str]:
    """FastAPI dependency: verify the caller's bearer token, return their user id.

    Returns None when no Authorization header is present - no route enforces
    auth today, so this stays permissive until one opts in via
    `Depends(get_current_user_id)`.
    """
    if authorization is None:
        return None

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Invalid Authorization header")

    claims = verify_supabase_jwt(token)
    user_id = claims.get("sub")
    request.state.user_id = user_id
    return user_id
