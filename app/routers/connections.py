"""No connection-by-id route, same reasoning as profile.py: the token
decides whose connections these are. provider in the path selects which
one - a different concern, not a whose-data leak."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.settings import settings
from app.db.session import get_db
from app.schemas.connection import (
    ConnectionOut,
    ConnectionProvider,
    ConnectionUpsert,
    OAuthStartOut,
)
from app.services.connectors import apollo_oauth
from app.services.connectors import connections as connections_service
from app.utils.http_client import get_client

router = APIRouter(prefix="/api/connections", tags=["connections"])


@router.get("", response_model=list[ConnectionOut])
async def list_connections(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[ConnectionOut]:
    connections = await connections_service.list_connection_status(db, user_id=user_id)
    return [ConnectionOut.model_validate(connection) for connection in connections]


@router.put("/{provider}", response_model=ConnectionOut)
async def put_connection(
    provider: ConnectionProvider,
    body: ConnectionUpsert,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ConnectionOut:
    connection = await connections_service.save_connection(
        db, user_id=user_id, provider=provider, api_key=body.api_key, client=get_client()
    )
    return ConnectionOut.model_validate(connection)


@router.delete("/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection(
    provider: ConnectionProvider,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await connections_service.delete_connection(db, user_id=user_id, provider=provider)


@router.post("/apollo/oauth/start", response_model=OAuthStartOut)
async def start_apollo_oauth(user_id: UUID = Depends(require_user_id)) -> OAuthStartOut:
    """Authenticated (unlike the callback below): only an already-signed-in
    Inroad user can start a connect. Returns the URL rather than redirecting
    itself, since the caller is a fetch, not a browser navigation - the
    frontend does the actual navigation once it has this."""
    if not apollo_oauth.is_configured():
        raise AppError(
            "apollo_oauth_unavailable", "Apollo connect isn't configured", status_code=503
        )
    state = apollo_oauth.create_connect_state(user_id)
    return OAuthStartOut(authorize_url=apollo_oauth.authorize_url(state))


@router.get("/apollo/oauth/callback")
async def apollo_oauth_callback(
    db: AsyncSession = Depends(get_db),
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    """No Authorization header on this request - it's Apollo redirecting the
    user's browser, not a fetch - so state is what says which Inroad user
    this is for (see apollo_oauth.create_connect_state)."""
    integrations_page = f"{settings.app_url.rstrip('/')}/integrations"

    if error or not code or not state:
        return RedirectResponse(f"{integrations_page}?apollo_error={error or 'cancelled'}")

    try:
        user_id = apollo_oauth.verify_connect_state(state)
        tokens = await apollo_oauth.exchange_code(code)
        await connections_service.save_oauth_connection(
            db, user_id=user_id, provider="apollo", tokens=tokens
        )
    except AppError as exc:
        return RedirectResponse(f"{integrations_page}?apollo_error={exc.code}")

    return RedirectResponse(f"{integrations_page}?apollo_connected=1")
