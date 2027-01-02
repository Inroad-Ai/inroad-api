"""Business logic for per-user, per-provider connections. Each provider is
either API-key (paste a key, validated against the provider before it's
saved - see _VALIDATORS) or OAuth (_OAUTH_MODULES) - never both for the
same provider. Apollo and Gmail are OAuth; Hunter and Prospeo are API-key; Lusha and
ContactOut are expected to be API-key too when they ship, slotting into
_VALIDATORS, not a schema change (see schemas/connection.py).

Never exposes an encrypted key or token past this module except through
get_decrypted_key / get_valid_oauth_access_token, which the enrichment
waterfall and the Gmail draft path call directly - the router never sees
either, encrypted or not.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto
from app.core.errors import AppError
from app.db import connections as connections_db
from app.models.connection import Connection
from app.services import oauth_once
from app.services.connectors import apollo_oauth, gmail_oauth, hunter, llm_keys, prospeo
from app.services.connectors.oauth import (
    INVALID_STATE,
    OAuthTokens,
    connect_state_frontend,
    connect_state_id,
    connect_state_return_to,
    create_connect_state,
    verify_connect_state,
)
from app.services.google_oauth import frontend_for

_VALIDATORS = {
    "hunter": hunter.validate_key,
    "prospeo": prospeo.validate_key,
    "openai": llm_keys.validate_openai,
    "groq": llm_keys.validate_groq,
    "modelscope": llm_keys.validate_modelscope,
    "gemini": llm_keys.validate_gemini,
    "xai": llm_keys.validate_xai,
    "claude": llm_keys.validate_claude,
}

# Every module here exposes the same four functions the flow needs, so the
# routes are one pair for all of them rather than a pair per provider.
_OAUTH_MODULES = {"apollo": apollo_oauth, "gmail": gmail_oauth}
_OAUTH_PROVIDERS = set(_OAUTH_MODULES)

# Refresh a bit before actual expiry so a caller never hands out a token
# that dies mid-request.
_TOKEN_REFRESH_BUFFER = timedelta(minutes=5)


async def validate_connection(provider: str, api_key: str, client: httpx.AsyncClient) -> bool:
    try:
        return await _VALIDATORS[provider](api_key, client)
    except httpx.HTTPError as exc:
        raise AppError(
            "connection_unreachable",
            f"Could not reach {provider} to verify the key. Try again.",
            status_code=502,
        ) from exc


async def save_connection(
    db: AsyncSession, *, user_id: UUID, provider: str, api_key: str, client: httpx.AsyncClient
) -> Connection:
    """Nothing is persisted on a rejected key - no zombie 'invalid' rows from
    a first-time save."""
    if provider in _OAUTH_PROVIDERS:
        raise AppError(
            "provider_uses_oauth",
            f"{provider} connects via OAuth - use the Connect button, not an API key",
            status_code=400,
        )
    if not await validate_connection(provider, api_key, client):
        raise AppError("connection_invalid", f"{provider} rejected this API key", status_code=422)

    return await connections_db.upsert_api_key_connection(
        db,
        user_id=user_id,
        provider=provider,
        encrypted_api_key=crypto.encrypt(api_key),
        status="connected",
        last_validated_at=datetime.now(UTC),
    )


async def save_oauth_connection(
    db: AsyncSession, *, user_id: UUID, provider: str, tokens: OAuthTokens
) -> Connection:
    return await connections_db.upsert_oauth_connection(
        db,
        user_id=user_id,
        provider=provider,
        encrypted_access_token=crypto.encrypt(tokens.access_token),
        encrypted_refresh_token=crypto.encrypt(tokens.refresh_token),
        token_expires_at=tokens.expires_at,
        status="connected",
        last_validated_at=datetime.now(UTC),
    )


async def list_connection_status(db: AsyncSession, *, user_id: UUID) -> list[Connection]:
    return await connections_db.list_connections(db, user_id=user_id)


async def mark_connection_invalid(db: AsyncSession, *, user_id: UUID, provider: str) -> None:
    """Record that a stored key stopped working, so the UI can prompt a
    re-connect. Called when the provider rejects the key on a live request,
    not at save time (a bad key is never saved in the first place)."""
    await connections_db.set_connection_status(
        db, user_id=user_id, provider=provider, status="invalid"
    )


async def delete_connection(db: AsyncSession, *, user_id: UUID, provider: str) -> None:
    deleted = await connections_db.delete_connection(db, user_id=user_id, provider=provider)
    if not deleted:
        raise AppError(
            "connection_not_found", f"No {provider} connection to remove", status_code=404
        )


async def get_connection_status(db: AsyncSession, *, user_id: UUID, provider: str) -> str | None:
    connection = await connections_db.get_connection(db, user_id=user_id, provider=provider)
    return connection.status if connection is not None else None


async def get_decrypted_key(db: AsyncSession, *, user_id: UUID, provider: str) -> str | None:
    """Internal only - never exposed by the router. The research pipeline
    calls this directly to fetch a user's own key before enrichment."""
    connection = await connections_db.get_connection(db, user_id=user_id, provider=provider)
    if connection is None or connection.status != "connected" or not connection.encrypted_api_key:
        return None
    return crypto.decrypt(connection.encrypted_api_key)


async def get_valid_oauth_access_token(
    db: AsyncSession, *, user_id: UUID, provider: str
) -> str | None:
    """Internal only - never exposed by the router. Refreshes the stored
    token first if it's within _TOKEN_REFRESH_BUFFER of expiring, so a
    caller (the enrichment waterfall, the Gmail draft path) never has to
    think about refresh itself."""
    connection = await connections_db.get_connection(db, user_id=user_id, provider=provider)
    if (
        connection is None
        or connection.status != "connected"
        or not connection.encrypted_refresh_token
    ):
        return None

    if (
        connection.token_expires_at is not None
        and connection.token_expires_at - datetime.now(UTC) > _TOKEN_REFRESH_BUFFER
    ):
        return crypto.decrypt(connection.encrypted_access_token)  # type: ignore[arg-type]

    refresh_token = crypto.decrypt(connection.encrypted_refresh_token)
    tokens = await _OAUTH_MODULES[provider].refresh_tokens(refresh_token)
    await save_oauth_connection(db, user_id=user_id, provider=provider, tokens=tokens)
    return tokens.access_token


def start_oauth(
    provider: str, user_id: UUID, *, return_to: str, frontend: str | None = None
) -> str:
    """The authorize URL to send the browser at, not a redirect: the caller
    is a fetch from an authenticated page, and only an already-signed-in
    Introlee user can start a connect."""
    module = _OAUTH_MODULES[provider]
    if not module.is_configured():
        raise AppError(
            f"{provider}_oauth_unavailable",
            f"Connecting {provider} isn't configured on this server",
            status_code=503,
        )
    state = create_connect_state(user_id, provider=provider, return_to=return_to, frontend=frontend)
    return module.authorize_url(state)


def oauth_return_to(state: str | None, *, provider: str) -> str | None:
    return connect_state_return_to(state, provider=provider)


def oauth_frontend(state: str | None, *, provider: str) -> str | None:
    """Checked against ALLOWED_ORIGIN again, so a redirect can only go to a listed site."""
    return frontend_for(connect_state_frontend(state, provider=provider))


def check_oauth_state(state: str, *, provider: str) -> None:
    verify_connect_state(state, provider=provider)


async def complete_oauth(
    db: AsyncSession, *, provider: str, code: str, state: str, user_id: UUID
) -> Connection:
    """The signed-in user has to be the one who started the connect. Without
    that, a link sent to someone else would save their account on the sender's."""
    if verify_connect_state(state, provider=provider) != user_id:
        raise AppError(
            "oauth_wrong_account",
            "A different Introlee account started this connection. Start it again from Settings.",
            status_code=403,
        )
    if not await oauth_once.claim(connect_state_id(state, provider=provider)):
        raise INVALID_STATE
    tokens = await _OAUTH_MODULES[provider].exchange_code(code)
    return await save_oauth_connection(db, user_id=user_id, provider=provider, tokens=tokens)
