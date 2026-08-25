"""Business logic for per-user, per-provider API-key connections. Apollo is
the only provider today; Lusha and ContactOut are meant to slot in as
another branch in _VALIDATORS, not a schema or API change (see
schemas/connection.py).

Never exposes an encrypted or raw key past this module except through
get_decrypted_key, which the research pipeline calls directly - the router
never sees a key, encrypted or not.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto
from app.core.errors import AppError
from app.db import connections as connections_db
from app.models.connection import Connection

# Sourced from tool metadata available at implementation time, not fetched
# from Apollo's live API reference directly - confirm path and header name
# against Apollo's own docs before relying on this in production.
_APOLLO_BASE_URL = "https://api.apollo.io/v1"
_APOLLO_VALIDATE_PATH = "/auth/health"


async def _validate_apollo_key(api_key: str, client: httpx.AsyncClient) -> bool:
    response = await client.get(
        f"{_APOLLO_BASE_URL}{_APOLLO_VALIDATE_PATH}", headers={"x-api-key": api_key}
    )
    return response.status_code == 200


_VALIDATORS = {"apollo": _validate_apollo_key}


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
    if not await validate_connection(provider, api_key, client):
        raise AppError("connection_invalid", f"{provider} rejected this API key", status_code=422)

    return await connections_db.upsert_connection(
        db,
        user_id=user_id,
        provider=provider,
        encrypted_api_key=crypto.encrypt(api_key),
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
    if connection is None or connection.status != "connected":
        return None
    return crypto.decrypt(connection.encrypted_api_key)
