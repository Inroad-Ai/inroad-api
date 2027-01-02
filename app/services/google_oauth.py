"""The Google side of "continue with Google": authorize URL, code exchange,
and id_token verification. Turning the result into an Introlee session is
services/auth.py's job.

Authorization code flow on the backend, not an implicit/browser flow: the
code-for-token exchange needs the client secret, which cannot go to a
browser.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from app.core.config import settings as app_config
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
    name: str | None = None


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15.0)


@lru_cache(maxsize=1)
def _jwks_client() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(_JWKS_URL)


def is_configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def _digest(browser_key: str) -> str:
    return hashlib.sha256(browser_key.encode()).hexdigest()


def create_state(
    return_to: str | None = None,
    browser_key: str | None = None,
    *,
    state_type: str = "oauth_state",
    secret: str | None = None,
    browser_digest: str | None = None,
) -> str:
    """A short signed JWT. It proves this backend started the request, and
    carries a digest of the key set as a cookie in the browser that did. The
    admin sign-in passes its own type and secret, and the digest itself: the
    admin app holds that key."""
    now = datetime.now(UTC)
    claims: dict[str, Any] = {"type": state_type, "iat": now, "exp": now + _STATE_TTL}
    if return_to:
        claims["return_to"] = return_to
    if browser_key:
        claims["browser"] = _digest(browser_key)
    elif browser_digest:
        claims["browser"] = browser_digest
    return jwt.encode(
        claims, secret if secret is not None else settings.jwt_secret, algorithm="HS256"
    )


def _state_claims(
    state: str, *, state_type: str = "oauth_state", secret: str | None = None
) -> dict[str, Any]:
    try:
        claims = jwt.decode(
            state, secret if secret is not None else settings.jwt_secret, algorithms=["HS256"]
        )
    except jwt.PyJWTError as exc:
        raise _INVALID_STATE from exc
    if claims.get("type") != state_type:
        raise _INVALID_STATE
    return claims


def verify_state(
    state: str, *, state_type: str = "oauth_state", secret: str | None = None
) -> str | None:
    """The frontend origin the sign-in started from, if the state carries one."""
    return _state_claims(state, state_type=state_type, secret=secret).get("return_to")


def state_browser_digest(state: str, *, state_type: str, secret: str) -> str:
    """The digest a valid state carries; a state without one is refused."""
    digest = _state_claims(state, state_type=state_type, secret=secret).get("browser")
    if not digest:
        raise _INVALID_STATE
    return digest


def attempt_cookie(state: str | None) -> str | None:
    """The name of the cookie that holds this attempt's key. None for a state that is not
    valid, or carries no digest."""
    try:
        digest = _state_claims(state or "").get("browser")
    except AppError:
        return None
    return f"inroad_google_oauth_{digest[:16]}" if digest else None


def verify_browser(state: str, browser_key: str | None) -> str:
    """Refuses a callback in any browser but the one that started the sign-in,
    so nobody can be signed in to someone else's account by a link. Returns the
    digest, which names this one attempt."""
    expected = _state_claims(state).get("browser")
    if not expected or not browser_key or not hmac.compare_digest(expected, _digest(browser_key)):
        raise _INVALID_STATE
    return expected


def frontend_for(*candidates: str | None) -> str | None:
    """The first candidate (a URL or an origin) whose origin is in ALLOWED_ORIGIN.
    Anything else is ignored, so a caller can never aim the redirect elsewhere."""
    allowed = {origin.lower() for origin in app_config.allowed_origins}
    for candidate in candidates:
        parts = urlsplit(candidate or "")
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        if origin in allowed:
            return origin
    return None


def state_return_to(state: str | None) -> str | None:
    """The frontend to send the user back to, or None when the state is missing,
    expired or forged. Never raises: the callback also uses it on error paths."""
    if not state:
        return None
    try:
        return frontend_for(verify_state(state))
    except AppError:
        return None


def authorize_url(state: str, *, redirect_uri: str | None = None) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri if redirect_uri is not None else settings.google_redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        # No refresh token is requested: this is a sign-in, and Introlee issues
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
                    "redirect_uri": (
                        redirect_uri if redirect_uri is not None else settings.google_redirect_uri
                    ),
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
    # Trusting one would let a Google account claim an Introlee account it
    # doesn't own, since sign-in links by email.
    if not claims.get("email_verified"):
        raise AppError(
            "google_email_unverified",
            "That Google account's email address isn't verified with Google",
            status_code=400,
        )

    name = claims.get("name")
    return GoogleIdentity(sub=sub, email=email, name=name if isinstance(name, str) else None)
