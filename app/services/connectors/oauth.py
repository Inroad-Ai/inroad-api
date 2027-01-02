"""The pieces every connector's OAuth flow shares: the token triple it ends
up with, and the signed state that survives the round trip to the provider
and back.

State is a short signed JWT: it carries which Introlee user started the
connect. A provider's callback is a plain browser GET with no Authorization
header, so it saves nothing; the site finishes the connect with the user's
token, and that user has to be the one named here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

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


def create_connect_state(
    user_id: UUID, *, provider: str, return_to: str = "integrations", frontend: str | None = None
) -> str:
    now = datetime.now(UTC)
    claims = {
        "type": f"{provider}_connect_state",
        "sub": str(user_id),
        "return_to": return_to,
        "jti": uuid4().hex,
        "iat": now,
        "exp": now + _CONNECT_STATE_TTL,
    }
    if frontend:
        claims["frontend"] = frontend
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256")


def _decode_connect_state(state: str, *, provider: str) -> dict:
    """The type claim is checked against the provider, so a state minted for
    one connector can't be replayed against another's callback."""
    try:
        claims = jwt.decode(state, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise INVALID_STATE from exc
    if claims.get("type") != f"{provider}_connect_state":
        raise INVALID_STATE
    return claims


def verify_connect_state(state: str, *, provider: str) -> UUID:
    claims = _decode_connect_state(state, provider=provider)
    try:
        return UUID(claims["sub"])
    except (KeyError, ValueError) as exc:
        raise INVALID_STATE from exc


def connect_state_id(state: str, *, provider: str) -> str:
    link_id = _decode_connect_state(state, provider=provider).get("jti")
    if not link_id:
        raise INVALID_STATE
    return link_id


def connect_state_return_to(state: str | None, *, provider: str) -> str | None:
    """Where the browser should land after the callback. None for a missing
    or bad state; the caller picks the default page rather than trusting it."""
    if not state:
        return None
    try:
        return _decode_connect_state(state, provider=provider).get("return_to")
    except AppError:
        return None


def connect_state_frontend(state: str | None, *, provider: str) -> str | None:
    """The site the connect started on. None for a missing or bad state."""
    if not state:
        return None
    try:
        return _decode_connect_state(state, provider=provider).get("frontend")
    except AppError:
        return None
