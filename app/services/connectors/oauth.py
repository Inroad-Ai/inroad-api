"""The pieces every connector's OAuth flow shares: the token triple it ends
up with, and the signed state that survives the round trip to the provider
and back.

State is a short signed JWT rather than a server-side session: it only has
to prove this callback answers a request this backend started, and carry
which Inroad user started it. A provider's callback is a plain browser GET
with no Authorization header to read the caller from.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt

from app.core.errors import AppError
from app.core.settings import settings

_CONNECT_STATE_TTL = timedelta(minutes=10)

INVALID_STATE = AppError(
    "invalid_oauth_state", "Connect request expired or was tampered with", status_code=400
)


@dataclass
class OAuthTokens:
    access_token: str
    refresh_token: str
    expires_at: datetime


def create_connect_state(user_id: UUID, *, provider: str) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "type": f"{provider}_connect_state",
            "sub": str(user_id),
            "iat": now,
            "exp": now + _CONNECT_STATE_TTL,
        },
        settings.jwt_secret,
        algorithm="HS256",
    )


def verify_connect_state(state: str, *, provider: str) -> UUID:
    """The type claim is checked against the provider, so a state minted for
    one connector can't be replayed against another's callback."""
    try:
        claims = jwt.decode(state, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise INVALID_STATE from exc
    if claims.get("type") != f"{provider}_connect_state":
        raise INVALID_STATE
    try:
        return UUID(claims["sub"])
    except (KeyError, ValueError) as exc:
        raise INVALID_STATE from exc
