"""The Apollo side of connecting a user's own Apollo account: authorize URL,
code exchange, and token refresh. Persisting the resulting tokens against an
Inroad user is services/connections.py's job - this module only talks to
Apollo.

Authorization code flow on the backend, not implicit: the code-for-token
exchange needs the client secret, which cannot go to a browser. Endpoints
and field names below are Apollo's documented OAuth 2.0 (partners) flow,
confirmed against docs.apollo.io, not guessed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID

import httpx
import jwt

from app.core.errors import AppError
from app.core.settings import settings

logger = logging.getLogger(__name__)

_AUTHORIZE_URL = "https://app.apollo.io/#/oauth/authorize"
_TOKEN_URL = "https://app.apollo.io/api/v1/oauth/token"

_CONNECT_STATE_TTL = timedelta(minutes=10)

_OAUTH_FAILED = AppError(
    "apollo_oauth_failed", "Could not connect your Apollo account", status_code=502
)
_INVALID_STATE = AppError(
    "invalid_oauth_state", "Apollo connect request expired or was tampered with", status_code=400
)


@dataclass
class ApolloTokens:
    access_token: str
    refresh_token: str
    expires_at: datetime


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15.0)


def is_configured() -> bool:
    return bool(settings.apollo_client_id and settings.apollo_client_secret)


def create_connect_state(user_id: UUID) -> str:
    """A short signed JWT, same reasoning as google_oauth.create_state, plus
    which Inroad user asked to connect: Apollo's callback is a plain browser
    GET with no Authorization header to read the caller from, so the state
    itself has to carry that."""
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "type": "apollo_connect_state",
            "sub": str(user_id),
            "iat": now,
            "exp": now + _CONNECT_STATE_TTL,
        },
        settings.jwt_secret,
        algorithm="HS256",
    )


def verify_connect_state(state: str) -> UUID:
    try:
        claims = jwt.decode(state, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise _INVALID_STATE from exc
    if claims.get("type") != "apollo_connect_state":
        raise _INVALID_STATE
    try:
        return UUID(claims["sub"])
    except (KeyError, ValueError) as exc:
        raise _INVALID_STATE from exc


def authorize_url(state: str) -> str:
    params = {
        "client_id": settings.apollo_client_id,
        "redirect_uri": settings.apollo_redirect_uri,
        "response_type": "code",
        "state": state,
        # scope omitted: defaults to whatever was registered for this app.
    }
    return f"{_AUTHORIZE_URL}?{urlencode(params)}"


def _tokens_from_response(payload: dict) -> ApolloTokens:
    access_token = payload.get("access_token")
    refresh_token = payload.get("refresh_token")
    expires_in = payload.get("expires_in")
    if not access_token or not refresh_token or expires_in is None:
        logger.error("apollo token response missing expected fields")
        raise _OAUTH_FAILED
    return ApolloTokens(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
    )


async def exchange_code(code: str) -> ApolloTokens:
    async with _client() as client:
        try:
            response = await client.post(
                _TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": settings.apollo_client_id,
                    "client_secret": settings.apollo_client_secret,
                    "redirect_uri": settings.apollo_redirect_uri,
                },
            )
        except httpx.HTTPError as exc:
            raise _OAUTH_FAILED from exc

    if response.status_code != 200:
        logger.error("apollo code exchange failed: %s %s", response.status_code, response.text)
        raise _OAUTH_FAILED

    return _tokens_from_response(response.json())


async def refresh_tokens(refresh_token: str) -> ApolloTokens:
    async with _client() as client:
        try:
            response = await client.post(
                _TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": settings.apollo_client_id,
                    "client_secret": settings.apollo_client_secret,
                },
            )
        except httpx.HTTPError as exc:
            raise _OAUTH_FAILED from exc

    if response.status_code != 200:
        logger.error("apollo token refresh failed: %s %s", response.status_code, response.text)
        raise _OAUTH_FAILED

    return _tokens_from_response(response.json())
