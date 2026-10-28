"""The Google side of "continue with Google": authorize URL, code exchange,
and id_token verification. Turning the result into an Inroad session is
services/auth.py's job.

Authorization code flow on the backend, not an implicit/browser flow: the
code-for-token exchange needs the client secret, which cannot go to a
browser.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from app.core.errors import AppError
from app.core.settings import settings

logger = logging.getLogger(__name__)

_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
_ISSUERS = ("https://accounts.google.com", "accounts.google.com")

_STATE_TTL = timedelta(minutes=10)

_OAUTH_FAILED = AppError(
    "google_oauth_failed", "Could not complete Google sign-in", status_code=502
)
_INVALID_STATE = AppError(
    "invalid_oauth_state", "Google sign-in request expired or was tampered with", status_code=400
)


@dataclass
class GoogleIdentity:
    sub: str
    email: str


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15.0)


@lru_cache(maxsize=1)
def _jwks_client() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(_JWKS_URL)


def is_configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def create_state(*, state_type: str = "oauth_state", secret: str | None = None) -> str:
    """A short signed JWT rather than a server-side session: the state only
    has to prove this callback answers a request this backend started, and a
    signature does that without anything to store or expire."""
    now = datetime.now(UTC)
    return jwt.encode(
        {"type": state_type, "iat": now, "exp": now + _STATE_TTL},
        secret or settings.jwt_secret,
        algorithm="HS256",
    )


def verify_state(state: str, *, state_type: str = "oauth_state", secret: str | None = None) -> None:
    try:
        claims = jwt.decode(state, secret or settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise _INVALID_STATE from exc
    if claims.get("type") != state_type:
        raise _INVALID_STATE


def authorize_url(state: str, *, redirect_uri: str | None = None) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri or settings.google_redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        # No refresh token is requested: this is a sign-in, and Inroad issues
        # its own session afterward. Sending outreach mail is a separate,
        # explicitly-granted Gmail connection.
        "access_type": "online",
        "prompt": "select_account",
    }
    return f"{_AUTHORIZE_URL}?{urlencode(params)}"


async def exchange_code(code: str, *, redirect_uri: str | None = None) -> GoogleIdentity:
    async with _client() as client:
        try:
            response = await client.post(
                _TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "redirect_uri": redirect_uri or settings.google_redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
        except httpx.HTTPError as exc:
            raise _OAUTH_FAILED from exc

    if response.status_code != 200:
        logger.error("google code exchange failed: %s %s", response.status_code, response.text)
        raise _OAUTH_FAILED

    id_token = response.json().get("id_token")
    if not id_token:
        logger.error("google code exchange returned no id_token")
        raise _OAUTH_FAILED

    return _identity_from_id_token(id_token)


def _identity_from_id_token(id_token: str) -> GoogleIdentity:
    try:
        signing_key = _jwks_client().get_signing_key_from_jwt(id_token)
        claims: dict[str, Any] = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=settings.google_client_id,
            issuer=list(_ISSUERS),
        )
    except jwt.PyJWTError as exc:
        logger.warning("google id_token rejected: %s", exc)
        raise _OAUTH_FAILED from exc

    sub = claims.get("sub")
    email = claims.get("email")
    if not sub or not email:
        raise _OAUTH_FAILED

    # Google can return an unverified address on some Workspace setups.
    # Trusting one would let a Google account claim an Inroad account it
    # doesn't own, since sign-in links by email.
    if not claims.get("email_verified"):
        raise AppError(
            "google_email_unverified",
            "That Google account's email address isn't verified with Google",
            status_code=400,
        )

    return GoogleIdentity(sub=sub, email=email)
