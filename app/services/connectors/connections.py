"""Business logic for per-user, per-provider connections. Each provider is
either API-key (paste a key, validated against the provider before it's
saved - see _VALIDATORS) or OAuth (_OAUTH_PROVIDERS) - never both for the
same provider. Apollo is OAuth; Lusha and ContactOut are expected to be
API-key when they ship, slotting into _VALIDATORS, not a schema change (see
schemas/connection.py).

Never exposes an encrypted key or token past this module except through
get_decrypted_key / get_valid_apollo_access_token, which the research
pipeline calls directly - the router never sees either, encrypted or not.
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
from app.services.connectors import apollo_oauth
from app.services.connectors.apollo_oauth import ApolloTokens

# No provider is API-key today (Apollo moved to OAuth) - ready for whichever
# of Lusha/ContactOut turns out not to offer OAuth.
_VALIDATORS: dict = {}

_OAUTH_PROVIDERS = {"apollo"}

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
    db: AsyncSession, *, user_id: UUID, provider: str, tokens: ApolloTokens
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


async def delete_connection(db: AsyncSession, *, user_id: UUID, provider: str) -> None:
    deleted = await connections_db.delete_connection(db, user_id=user_id, provider=provider)
    if not deleted:
        raise AppError(
            "connection_not_found", f"No {provider} connection to remove", status_code=404
        )


async def get_decrypted_key(db: AsyncSession, *, user_id: UUID, provider: str) -> str | None:
    """Internal only - never exposed by the router. The research pipeline
    calls this directly to fetch a user's own key before enrichment."""
    connection = await connections_db.get_connection(db, user_id=user_id, provider=provider)
    if connection is None or connection.status != "connected" or not connection.encrypted_api_key:
        return None
    return crypto.decrypt(connection.encrypted_api_key)


async def get_valid_apollo_access_token(db: AsyncSession, *, user_id: UUID) -> str | None:
    """Internal only - never exposed by the router. Refreshes the stored
    token first if it's within _TOKEN_REFRESH_BUFFER of expiring, so a
    caller (the research pipeline) never has to think about refresh itself."""
    connection = await connections_db.get_connection(db, user_id=user_id, provider="apollo")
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
    tokens = await apollo_oauth.refresh_tokens(refresh_token)
    await save_oauth_connection(db, user_id=user_id, provider="apollo", tokens=tokens)
    return tokens.access_token
