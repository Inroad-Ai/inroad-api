"""Gmail API transport for transactional auth email.

Not SMTP: see project-overview.md. The sender is a dedicated account
authorized once for gmail.send, so this needs no signed-in user, which is
the whole point for verification and password-reset mail.
"""

from __future__ import annotations

import base64
import logging
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Optional

import httpx

from app.core.errors import AppError
from app.core.settings import settings

logger = logging.getLogger(__name__)

_TOKEN_URL = "https://oauth2.googleapis.com/token"
_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

# Refresh a minute early rather than racing the expiry on a send.
_EXPIRY_MARGIN = timedelta(seconds=60)

_access_token: Optional[str] = None
_access_token_expires_at: Optional[datetime] = None


def _client() -> httpx.AsyncClient:
    """Its own client, not utils/http_client's shared one: that one carries
    a scraper User-Agent and the short per-lookup research timeout."""
    return httpx.AsyncClient(timeout=15.0)


def is_configured() -> bool:
    return bool(
        settings.gmail_refresh_token
        and settings.gmail_sender_email
        and settings.google_client_id
        and settings.google_client_secret
    )


def reset_access_token_cache() -> None:
    global _access_token, _access_token_expires_at
    _access_token = None
    _access_token_expires_at = None


async def _get_access_token() -> str:
    global _access_token, _access_token_expires_at

    now = datetime.now(timezone.utc)
    if _access_token and _access_token_expires_at and now < _access_token_expires_at:
        return _access_token

    async with _client() as client:
        try:
            response = await client.post(
                _TOKEN_URL,
                data={
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "refresh_token": settings.gmail_refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        except httpx.HTTPError as exc:
            raise AppError(
                "email_send_failed", "Could not reach the mail provider", status_code=502
            ) from exc

    if response.status_code != 200:
        logger.error("gmail token refresh failed: %s %s", response.status_code, response.text)
        raise AppError(
            "email_send_failed", "Could not authenticate with the mail provider", status_code=502
        )

    payload = response.json()
    _access_token = payload["access_token"]
    _access_token_expires_at = now + timedelta(seconds=payload.get("expires_in", 3600)) - _EXPIRY_MARGIN
    return _access_token


def _build_raw_message(*, to: str, subject: str, body: str) -> str:
    message = EmailMessage()
    message["To"] = to
    message["From"] = settings.gmail_sender_email
    message["Subject"] = subject
    message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


async def send_email(*, to: str, subject: str, body: str) -> None:
    """A send failure is logged and swallowed, never raised to the caller.
    Signup and forgot-password must not fail (or reveal anything) because
    the mail provider is having a bad day; the user can request another
    link. The log is the operator's signal that mail is broken."""
    if not is_configured():
        logger.warning(
            "gmail not configured, email not sent. to=%s subject=%s body=%s", to, subject, body
        )
        return

    try:
        access_token = await _get_access_token()
        async with _client() as client:
            response = await client.post(
                _SEND_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                json={"raw": _build_raw_message(to=to, subject=subject, body=body)},
            )
    except (AppError, httpx.HTTPError):
        logger.exception("email send failed to=%s subject=%s", to, subject)
        return

    if response.status_code >= 400:
        logger.error(
            "email send rejected to=%s status=%s body=%s", to, response.status_code, response.text
        )
