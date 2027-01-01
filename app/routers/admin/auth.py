from __future__ import annotations

from urllib.parse import urlencode

import jwt
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin_auth import AdminActor, require_admin
from app.core.admin_security import decode_login_metadata
from app.core.errors import AppError
from app.core.settings import settings
from app.db.session import get_db
from app.schemas.admin.auth import ExchangeLoginCodeRequest, ExchangeLoginCodeResponse
from app.services import google_oauth
from app.services.admin import auth as admin_auth

router = APIRouter(prefix="/admin/auth", tags=["admin-auth"])


def _callback_url(**params: str) -> str:
    return f"{settings.admin_app_url.rstrip('/')}/auth/callback?{urlencode(params)}"


@router.get("/google/start")
async def google_start(
    browser: str = Query(pattern=r"^[0-9a-f]{64}$"),
) -> RedirectResponse:
    """`browser` is the SHA-256 of a key the admin app keeps in a cookie. The
    login code at the end of the sign-in works only with that key, so a link
    cannot sign one person's browser in to another's account."""
    if not google_oauth.is_configured():
        raise AppError(
            "google_oauth_unavailable", "Google sign-in isn't configured", status_code=503
        )
    state = google_oauth.create_state(
        state_type="admin_oauth_state",
        secret=settings.admin_jwt_secret,
        browser_digest=browser,
    )
    return RedirectResponse(
        google_oauth.authorize_url(state, redirect_uri=settings.admin_google_redirect_uri)
    )


@router.get("/google/callback")
async def google_callback(
    request: Request,
    db: AsyncSession = Depends(get_db),
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    if error or not code or not state:
        return RedirectResponse(_callback_url(error=error or "cancelled"))
    try:
        digest = google_oauth.state_browser_digest(
            state, state_type="admin_oauth_state", secret=settings.admin_jwt_secret
        )
        identity = await google_oauth.exchange_code(
            code, redirect_uri=settings.admin_google_redirect_uri
        )
        login_code = await admin_auth.issue_login_code(
            db,
            email=identity.email,
            digest=digest,
            request_id=getattr(request.state, "request_id", None),
        )
    except AppError as exc:
        return RedirectResponse(_callback_url(error=exc.code))
    return RedirectResponse(_callback_url(code=login_code))


@router.post("/exchange", response_model=ExchangeLoginCodeResponse)
async def exchange(
    body: ExchangeLoginCodeRequest,
    request: Request,
    login_metadata: str | None = Header(default=None, alias="X-Inroad-Admin-Login-Metadata"),
    db: AsyncSession = Depends(get_db),
) -> ExchangeLoginCodeResponse:
    """Exchange a one-time code for the Next server's cookie hand-off.

    This endpoint is called server-to-server by the Next route handler. The
    public browser never receives this response, and the API never accepts
    the cookie—only a bearer token forwarded by the Next server.
    """
    if login_metadata is None:
        raise AppError(
            "invalid_admin_exchange", "Admin sign-in exchange is invalid", status_code=401
        )
    try:
        user_agent = decode_login_metadata(login_metadata)
    except jwt.PyJWTError as exc:
        raise AppError(
            "invalid_admin_exchange", "Admin sign-in exchange is invalid", status_code=401
        ) from exc

    token, expires_at, _ = await admin_auth.exchange_login_code(
        db,
        code=body.code,
        browser_key=body.browser_key,
        user_agent=user_agent,
        request_id=getattr(request.state, "request_id", None),
    )
    return ExchangeLoginCodeResponse(session_token=token, expires_at=expires_at)


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    actor: AdminActor = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> None:
    await admin_auth.logout(
        db,
        admin_user_id=actor.user.id,
        session_id=actor.session_id,
        request_id=getattr(request.state, "request_id", None),
    )
