"""Apollo's OAuth 2.0 flow - authorize URL, code exchange, token refresh.
Design rationale in inroad-docs docs/architecture/services/api.md."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx

from app.core.errors import AppError
from app.core.settings import settings
from app.services.connectors.oauth import OAuthTokens

logger = logging.getLogger(__name__)

_AUTHORIZE_URL = "https://app.apollo.io/#/oauth/authorize"
_TOKEN_URL = "https://app.apollo.io/api/v1/oauth/token"

_OAUTH_FAILED = AppError(
    "apollo_oauth_failed", "Could not connect your Apollo account", status_code=502
)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15.0)


def is_configured() -> bool:
    return bool(settings.apollo_client_id and settings.apollo_client_secret)


def authorize_url(state: str) -> str:
    params = {
        "client_id": settings.apollo_client_id,
        "redirect_uri": settings.apollo_redirect_uri,
        "response_type": "code",
        "state": state,
        # scope omitted: defaults to whatever was registered for this app.
    }
    return f"{_AUTHORIZE_URL}?{urlencode(params)}"


def _tokens_from_response(payload: dict) -> OAuthTokens:
    access_token = payload.get("access_token")
    refresh_token = payload.get("refresh_token")
    expires_in = payload.get("expires_in")
    if not access_token or not refresh_token or expires_in is None:
        logger.error("apollo token response missing expected fields")
        raise _OAUTH_FAILED
    return OAuthTokens(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
    )


async def exchange_code(code: str) -> OAuthTokens:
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


async def refresh_tokens(refresh_token: str) -> OAuthTokens:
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
