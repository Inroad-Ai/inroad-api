"""A user's own Gmail connection - authorize URL, code exchange, token
refresh. Separate from google_oauth.py, which is sign-in: that flow asks for
identity scopes and no refresh token, this one asks for mailbox access and
needs offline access to keep it. Design rationale in project-overview.md,
"Gmail connection, drafts, and sending".
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx

from app.core.errors import AppError
from app.core.settings import settings
from app.services.connectors.oauth import OAuthTokens

logger = logging.getLogger(__name__)

_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"

# gmail.compose covers both halves of what this connector does: gmail.send
# can only send, so it cannot create the draft, while compose does both.
# gmail.metadata reads headers only, never bodies: enough to see that someone
# replied in a thread we sent, so follow-ups stop.
_SCOPE = (
    "https://www.googleapis.com/auth/gmail.compose https://www.googleapis.com/auth/gmail.metadata"
)

_OAUTH_FAILED = AppError("gmail_oauth_failed", "Could not connect your Gmail", status_code=502)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15.0)


def is_configured() -> bool:
    """Shares the Google OAuth client with sign-in; only the redirect URI
    differs, and it has to be registered on that same client."""
    return bool(
        settings.google_client_id and settings.google_client_secret and settings.gmail_redirect_uri
    )


def authorize_url(state: str) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.gmail_redirect_uri,
        "response_type": "code",
        "scope": _SCOPE,
        "state": state,
        # Google returns a refresh token only on a consent that explicitly
        # asks for offline access, and only on the first one unless consent
        # is forced. Without both, reconnecting a previously-connected
        # account silently yields an access token that expires in an hour
        # and nothing to renew it with.
        "access_type": "offline",
        "prompt": "consent",
    }
    return f"{_AUTHORIZE_URL}?{urlencode(params)}"


def _tokens_from_response(payload: dict, *, refresh_token: str | None = None) -> OAuthTokens:
    access_token = payload.get("access_token")
    expires_in = payload.get("expires_in")
    granted_refresh = payload.get("refresh_token") or refresh_token
    if not access_token or not granted_refresh or expires_in is None:
        logger.error("google token response missing expected fields")
        raise _OAUTH_FAILED
    return OAuthTokens(
        access_token=access_token,
        refresh_token=granted_refresh,
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
    )


async def _post_token_request(data: dict[str, str]) -> dict:
    async with _client() as client:
        try:
            response = await client.post(_TOKEN_URL, data=data)
        except httpx.HTTPError as exc:
            raise _OAUTH_FAILED from exc

    if response.status_code != 200:
        logger.error("gmail token request failed: %s %s", response.status_code, response.text)
        raise _OAUTH_FAILED

    return response.json()


async def exchange_code(code: str) -> OAuthTokens:
    payload = await _post_token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": settings.gmail_redirect_uri,
        }
    )
    return _tokens_from_response(payload)


async def refresh_tokens(refresh_token: str) -> OAuthTokens:
    """Google's refresh response carries no refresh_token, so the existing
    one is carried forward. Persisting what the response literally contains
    would blank it and break every later refresh."""
    payload = await _post_token_request(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
        }
    )
    return _tokens_from_response(payload, refresh_token=refresh_token)
