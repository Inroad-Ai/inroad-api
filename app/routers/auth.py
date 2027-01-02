"""HTTP layer for the auth stack: email+password with confirmation, password
reset, Google sign-in, and session refresh."""

from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import enforce, limit_by_ip, limit_by_user, normalized_email
from app.core.rate_limit_policies import (
    AUTH_EMAIL_PER_EMAIL,
    AUTH_EMAIL_PER_IP,
    AUTH_TOKEN_PER_IP,
    CHANGE_PASSWORD_PER_USER,
    DATA_EXPORT_PER_USER,
    DELETE_ACCOUNT_PER_USER,
    LOGIN_PER_EMAIL,
    LOGIN_PER_IP,
    SIGNUP_PER_IP,
)
from app.core.settings import settings
from app.db.session import get_db
from app.schemas.auth import (
    ChangePasswordRequest,
    CurrentUser,
    DeleteAccountRequest,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    MessageResponse,
    RefreshRequest,
    RefreshResponse,
    ResendVerificationRequest,
    ResetPasswordRequest,
    SignupRequest,
    TokenPair,
    VerifyEmailRequest,
)
from app.services import account_deletion, data_export, google_oauth, oauth_once
from app.services import auth as auth_service

router = APIRouter(prefix="/api/auth", tags=["auth"])

_CHECK_YOUR_INBOX = "If that address has an account, a link is on its way."


@router.post(
    "/signup",
    response_model=MessageResponse,
    status_code=201,
    dependencies=[Depends(limit_by_ip(SIGNUP_PER_IP))],
)
async def signup(body: SignupRequest, db: AsyncSession = Depends(get_db)) -> MessageResponse:
    """No session comes back: the account isn't usable until the emailed
    link is clicked."""
    await auth_service.signup(db, email=body.email, password=body.password)
    return MessageResponse(detail="Check your email for a confirmation link.")


@router.post(
    "/verify-email",
    response_model=TokenPair,
    dependencies=[Depends(limit_by_ip(AUTH_TOKEN_PER_IP))],
)
async def verify_email(body: VerifyEmailRequest, db: AsyncSession = Depends(get_db)) -> TokenPair:
    return await auth_service.verify_email(db, token=body.token)


@router.post(
    "/resend-verification",
    response_model=MessageResponse,
    dependencies=[Depends(limit_by_ip(AUTH_EMAIL_PER_IP))],
)
async def resend_verification(
    body: ResendVerificationRequest, db: AsyncSession = Depends(get_db)
) -> MessageResponse:
    await enforce(AUTH_EMAIL_PER_EMAIL, normalized_email(body.email))
    await auth_service.resend_verification(db, email=body.email)
    return MessageResponse(detail=_CHECK_YOUR_INBOX)


@router.post("/login", response_model=TokenPair, dependencies=[Depends(limit_by_ip(LOGIN_PER_IP))])
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)) -> TokenPair:
    await enforce(LOGIN_PER_EMAIL, normalized_email(body.email))
    return await auth_service.login(db, email=body.email, password=body.password)


@router.post(
    "/forgot-password",
    response_model=MessageResponse,
    dependencies=[Depends(limit_by_ip(AUTH_EMAIL_PER_IP))],
)
async def forgot_password(
    body: ForgotPasswordRequest, db: AsyncSession = Depends(get_db)
) -> MessageResponse:
    await enforce(AUTH_EMAIL_PER_EMAIL, normalized_email(body.email))
    await auth_service.forgot_password(db, email=body.email)
    return MessageResponse(detail=_CHECK_YOUR_INBOX)


@router.post(
    "/reset-password",
    response_model=TokenPair,
    dependencies=[Depends(limit_by_ip(AUTH_TOKEN_PER_IP))],
)
async def reset_password(
    body: ResetPasswordRequest, db: AsyncSession = Depends(get_db)
) -> TokenPair:
    return await auth_service.reset_password(db, token=body.token, password=body.password)


_GOOGLE_COOKIE_PATH = "/api/auth/google"


@router.get("/google/start")
async def google_start(
    request: Request, return_to: str | None = Query(default=None, max_length=300)
) -> RedirectResponse:
    if not google_oauth.is_configured():
        raise AppError(
            "google_oauth_unavailable", "Google sign-in isn't configured", status_code=503
        )
    # The page that sent the browser here decides where the session returns to,
    # so several frontends can share this API. The Referer is the fallback.
    frontend = google_oauth.frontend_for(return_to, request.headers.get("referer"))
    browser_key = secrets.token_urlsafe(32)
    state = google_oauth.create_state(frontend, browser_key)
    response = RedirectResponse(google_oauth.authorize_url(state))
    response.set_cookie(
        # One cookie per attempt: a second click or tab must not replace the first one's key.
        google_oauth.attempt_cookie(state),
        browser_key,
        max_age=600,
        path=_GOOGLE_COOKIE_PATH,
        httponly=True,
        secure=settings.google_redirect_uri.startswith("https://"),
        # Lax still sends it on Google's top-level redirect back.
        samesite="lax",
    )
    return response


@router.get("/google/callback")
async def google_callback(
    request: Request,
    db: AsyncSession = Depends(get_db),
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    """Hands the session to the frontend in the URL fragment, not the query
    string: a fragment is never sent to a server, so the tokens stay out of
    access logs and Referer headers on the way through."""
    frontend = google_oauth.state_return_to(state) or settings.app_url
    frontend_callback = f"{frontend.rstrip('/')}/auth/callback"
    cookie = google_oauth.attempt_cookie(state)

    def _back(**params: str) -> RedirectResponse:
        response = RedirectResponse(f"{frontend_callback}#{urlencode(params)}")
        if cookie:
            response.delete_cookie(cookie, path=_GOOGLE_COOKIE_PATH)
        return response

    if error or not code or not state:
        return _back(error=error or "cancelled")

    try:
        attempt = google_oauth.verify_browser(state, request.cookies.get(cookie or ""))
        if not await oauth_once.claim(attempt):
            return _back(error="invalid_oauth_state")
        identity = await google_oauth.exchange_code(code)
        tokens = await auth_service.sign_in_with_google(
            db, google_sub=identity.sub, email=identity.email, name=identity.name
        )
    except AppError as exc:
        return _back(error=exc.code)

    return _back(access_token=tokens.access_token, refresh_token=tokens.refresh_token)


@router.get("/me", response_model=CurrentUser)
async def me(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    user = await auth_service.get_user(db, user_id=user_id)
    return CurrentUser.model_validate(user)


@router.get("/export", dependencies=[Depends(limit_by_user(DATA_EXPORT_PER_USER))])
async def export_data(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Everything the account holds, for the person to keep a copy of."""
    return await data_export.export_for(db, user_id=user_id)


@router.post(
    "/password",
    response_model=TokenPair,
    dependencies=[Depends(limit_by_user(CHANGE_PASSWORD_PER_USER))],
)
async def change_password(
    body: ChangePasswordRequest,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> TokenPair:
    """Signs out every other session; the pair returned keeps this one."""
    return await auth_service.change_password(
        db,
        user_id=user_id,
        current_password=body.current_password,
        new_password=body.new_password,
    )


@router.post(
    "/delete-account",
    response_model=MessageResponse,
    dependencies=[Depends(limit_by_user(DELETE_ACCOUNT_PER_USER))],
)
async def delete_account(
    body: DeleteAccountRequest,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    """Removes the account and everything held for it. Cannot be undone."""
    await account_deletion.delete_account(
        db, user_id=user_id, email=body.email, password=body.password
    )
    return MessageResponse(detail="Your account has been deleted.")


@router.post("/refresh", response_model=RefreshResponse)
async def refresh(body: RefreshRequest, db: AsyncSession = Depends(get_db)) -> RefreshResponse:
    access_token = await auth_service.refresh(db, refresh_token=body.refresh_token)
    return RefreshResponse(access_token=access_token)


@router.post("/logout", response_model=MessageResponse)
async def logout(body: LogoutRequest, db: AsyncSession = Depends(get_db)) -> MessageResponse:
    await auth_service.logout(db, refresh_token=body.refresh_token)
    return MessageResponse(detail="Logged out")
