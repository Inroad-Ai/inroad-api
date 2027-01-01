"""No connection-by-id route, same reasoning as profile.py: the token
decides whose connections these are. provider in the path selects which
one - a different concern, not a whose-data leak."""

from __future__ import annotations

from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import KEY_SAVE_PER_USER
from app.core.settings import settings
from app.db.session import get_db
from app.schemas.connection import (
    ConnectionOut,
    ConnectionProvider,
    ConnectionUpsert,
    MailboxOut,
    OAuthCompleteIn,
    OAuthProvider,
    OAuthReturnTo,
    OAuthStartOut,
)
from app.services.connectors import connections as connections_service
from app.services.connectors import gmail_api
from app.services.google_oauth import frontend_for
from app.utils.http_client import get_client

router = APIRouter(prefix="/api/connections", tags=["connections"])

_RETURN_PAGES: dict[str, str] = {
    "integrations": "/integrations",
    "onboarding": "/onboarding/connect",
}


@router.get("", response_model=list[ConnectionOut])
async def list_connections(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[ConnectionOut]:
    connections = await connections_service.list_connection_status(db, user_id=user_id)
    return [ConnectionOut.model_validate(connection) for connection in connections]


@router.get("/gmail/mailbox", response_model=MailboxOut)
async def gmail_mailbox(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MailboxOut:
    """The account email goes out from, so it can be shown before a send."""
    token = await connections_service.get_valid_oauth_access_token(
        db, user_id=user_id, provider="gmail"
    )
    return MailboxOut(email=await gmail_api.mailbox_address(token) if token else None)


@router.put(
    "/{provider}",
    response_model=ConnectionOut,
    dependencies=[Depends(limit_by_user(KEY_SAVE_PER_USER))],
)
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


@router.post("/{provider}/oauth/start", response_model=OAuthStartOut)
async def start_oauth(
    provider: OAuthProvider,
    request: Request,
    return_to: OAuthReturnTo = Query(default="integrations"),
    user_id: UUID = Depends(require_user_id),
) -> OAuthStartOut:
    """Authenticated, unlike the callback below. Returns the URL rather than
    redirecting itself, since the caller is a fetch, not a browser
    navigation - the frontend does the navigation once it has this."""
    frontend = frontend_for(request.headers.get("origin"), request.headers.get("referer"))
    return OAuthStartOut(
        authorize_url=connections_service.start_oauth(
            provider, user_id, return_to=return_to, frontend=frontend
        )
    )


@router.get("/{provider}/oauth/callback")
async def oauth_callback(
    provider: OAuthProvider,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    """The provider redirecting the user's browser, so there is no login to
    check and nothing is saved here. The code goes back to the site, which
    finishes the connect through oauth/complete with the user's token."""
    return_to = connections_service.oauth_return_to(state, provider=provider)
    return_page = _RETURN_PAGES.get(return_to or "", _RETURN_PAGES["integrations"])
    # Back to the site the person connected from: sign-ins are per site.
    site = connections_service.oauth_frontend(state, provider=provider) or settings.app_url
    base = site.rstrip("/")

    # urlencode, not an f-string: `error` is whatever the provider put in
    # the callback, and an unescaped `&` in it would let a crafted callback
    # add query params of its own - `connected=gmail` among them, which the
    # landing page reads as a successful connect.
    def _back(page: str, **params: str) -> RedirectResponse:
        return RedirectResponse(f"{base}{page}?{urlencode(params)}")

    if error or not code or not state:
        return _back(return_page, connect_error=error or "cancelled", provider=provider)

    try:
        connections_service.check_oauth_state(state, provider=provider)
    except AppError as exc:
        return _back(return_page, connect_error=exc.code, provider=provider)

    # Always the integrations page: it is the one that finishes a connect.
    return _back(
        _RETURN_PAGES["integrations"], provider=provider, connect_code=code, connect_state=state
    )


@router.post("/{provider}/oauth/complete", response_model=ConnectionOut)
async def complete_oauth(
    provider: OAuthProvider,
    body: OAuthCompleteIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ConnectionOut:
    connection = await connections_service.complete_oauth(
        db, provider=provider, code=body.code, state=body.state, user_id=user_id
    )
    return ConnectionOut.model_validate(connection)
