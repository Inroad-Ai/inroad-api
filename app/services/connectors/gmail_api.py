"""The Gmail calls Inroad makes against a user's own mailbox: write a draft,
or send. Distinct from services/email.py, which sends transactional auth
mail from one dedicated account - this acts as whoever connected their
mailbox.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from email.message import EmailMessage

import httpx

from app.core.errors import AppError
from app.utils.email_html import to_html

logger = logging.getLogger(__name__)

_DRAFTS_URL = "https://gmail.googleapis.com/gmail/v1/users/me/drafts"
_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

_DRAFT_FAILED = AppError("gmail_draft_failed", "Gmail would not accept the draft", status_code=502)
_SEND_FAILED = AppError("gmail_send_failed", "Gmail would not send the message", status_code=502)
_TOKEN_REJECTED = AppError(
    "gmail_token_rejected",
    "Gmail rejected the connection. Reconnect it on the Integrations page.",
    status_code=401,
)


@dataclass
class GmailSend:
    message_id: str
    thread_id: str


@dataclass
class GmailDraft:
    draft_id: str
    message_id: str

    @property
    def url(self) -> str:
        """Best effort: it opens the compose window for this draft when the
        connected mailbox is the browser's first signed-in Google account
        (the /u/0 in the path). It lands on the drafts list otherwise, which
        is still where the draft is."""
        return f"https://mail.google.com/mail/u/0/#drafts?compose={self.message_id}"


def _client() -> httpx.AsyncClient:
    """Its own client, not utils/http_client's shared one: that carries a
    scraper User-Agent and the short per-lookup research timeout."""
    return httpx.AsyncClient(timeout=15.0)


def _raw_message(*, to: str, subject: str, body: str) -> str:
    # No From header: Gmail stamps the connected mailbox's own address, and
    # it rejects a draft claiming to be from anyone else.
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    # Both parts, not HTML alone: set_content first makes the plain text the
    # fallback a client that won't render HTML falls back to, and the draft
    # is authored as plain text anyway.
    message.set_content(body)
    message.add_alternative(to_html(body), subtype="html")
    # Gmail wants base64url of the RFC 2822 bytes, not standard base64: the
    # + and / of the standard alphabet are rejected.
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


async def create_draft(access_token: str, *, to: str, subject: str, body: str) -> GmailDraft:
    raw = _raw_message(to=to, subject=subject, body=body)

    async with _client() as client:
        try:
            response = await client.post(
                _DRAFTS_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                json={"message": {"raw": raw}},
            )
        except httpx.HTTPError as exc:
            raise _DRAFT_FAILED from exc

    if response.status_code in (401, 403):
        logger.warning("gmail rejected the token: %s", response.status_code)
        raise _TOKEN_REJECTED
    if response.status_code not in (200, 201):
        logger.error("gmail draft failed: %s %s", response.status_code, response.text)
        raise _DRAFT_FAILED

    payload = response.json()
    draft_id = payload.get("id")
    message_id = (payload.get("message") or {}).get("id")
    if not draft_id or not message_id:
        logger.error("gmail draft response missing ids")
        raise _DRAFT_FAILED

    return GmailDraft(draft_id=draft_id, message_id=message_id)


async def send_message(access_token: str, *, to: str, subject: str, body: str) -> GmailSend:
    """Irreversible the moment Gmail accepts it. Gmail's own "Undo Send" is a
    delay in its web client, not a server feature, so there is nothing to
    call to take this back - the confirm step in the UI is the only guard."""
    raw = _raw_message(to=to, subject=subject, body=body)

    async with _client() as client:
        try:
            response = await client.post(
                _SEND_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                json={"raw": raw},
            )
        except httpx.HTTPError as exc:
            raise _SEND_FAILED from exc

    if response.status_code in (401, 403):
        logger.warning("gmail rejected the token on send: %s", response.status_code)
        raise _TOKEN_REJECTED
    if response.status_code not in (200, 201):
        logger.error("gmail send failed: %s %s", response.status_code, response.text)
        raise _SEND_FAILED

    payload = response.json()
    message_id = payload.get("id")
    thread_id = payload.get("threadId")
    if not message_id or not thread_id:
        logger.error("gmail send response missing ids")
        raise _SEND_FAILED

    return GmailSend(message_id=message_id, thread_id=thread_id)
