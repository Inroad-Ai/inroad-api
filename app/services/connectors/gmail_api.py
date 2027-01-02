"""The Gmail calls Introlee makes against a user's own mailbox: write a draft,
or send. Distinct from services/email.py, which sends transactional auth
mail from one dedicated account - this acts as whoever connected their
mailbox.
"""

from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from urllib.parse import urlencode

import httpx

from app.core.errors import AppError
from app.utils import mail_headers
from app.utils.email_html import to_html

logger = logging.getLogger(__name__)

_DRAFTS_URL = "https://gmail.googleapis.com/gmail/v1/users/me/drafts"
_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
_PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
_THREAD_URL = "https://gmail.googleapis.com/gmail/v1/users/me/threads/{thread_id}"

_DRAFT_FAILED = AppError("gmail_draft_failed", "Gmail would not accept the draft", status_code=502)
_SEND_FAILED = AppError("gmail_send_failed", "Gmail would not send the message", status_code=502)
# Distinct from the two above on purpose: those mean Gmail answered and
# refused, so nothing was sent. This one means the answer never arrived, and
# the message may or may not have gone out.
_UNREACHABLE = AppError("gmail_unreachable", "Could not reach Gmail", status_code=504)
_TOKEN_REJECTED = AppError(
    "gmail_token_rejected",
    "Gmail rejected the connection. Reconnect it on the Integrations page.",
    status_code=401,
)

# A 403 that reconnecting actually fixes. Gmail also returns 403 for quota,
# a Workspace admin policy, and the API being disabled on the project -
# telling someone to reconnect for any of those sends them round a loop
# that cannot help.
_RECONNECTABLE_403 = ("insufficientpermissions", "accesstokenscopeinsufficient", "forbidden")

_HEADER_WHITESPACE = re.compile(r"\s+")


@dataclass
class GmailSend:
    message_id: str
    thread_id: str


@dataclass
class GmailDraft:
    draft_id: str
    message_id: str


@dataclass
class ThreadActivity:
    replied: bool = False
    bounced: bool = False
    # The mailbox owner sent something.
    answered: bool = False


def draft_url(message_id: str, account_email: str | None) -> str:
    """`authuser` addresses the mailbox by name, so the link opens the right
    account even when it isn't the browser's first signed-in one. The /u/0
    fallback is only used when the address couldn't be read, and it opens
    the wrong account's drafts for anyone signed into several."""
    if account_email:
        query = urlencode({"authuser": account_email})
        return f"https://mail.google.com/mail/u/?{query}#drafts?compose={message_id}"
    return f"https://mail.google.com/mail/u/0/#drafts?compose={message_id}"


def _client() -> httpx.AsyncClient:
    """Its own client, not utils/http_client's shared one: that carries a
    scraper User-Agent and the short per-lookup research timeout."""
    return httpx.AsyncClient(timeout=15.0)


def _header_safe(value: str) -> str:
    """Collapses every run of whitespace, newlines included. Python's email
    policy raises a bare ValueError on a header carrying a linefeed, which
    would surface as an opaque 500 - and a model or a user editing the
    subject field can produce one."""
    return _HEADER_WHITESPACE.sub(" ", value).strip()


def _refusal(response: httpx.Response, fallback: AppError) -> AppError:
    """Gmail's own message, when it has one worth showing. The reason code
    is what separates a dead token from a quota or a policy block, and only
    the first is worth telling someone to reconnect over."""
    try:
        error = response.json().get("error") or {}
    except ValueError:
        return fallback

    message = error.get("message") or ""
    reasons = {
        str(item.get("reason", "")).lower().replace("_", "") for item in error.get("errors") or []
    }
    reasons.add(str(error.get("status", "")).lower().replace("_", ""))

    if response.status_code == 401 or reasons & set(_RECONNECTABLE_403):
        return _TOKEN_REJECTED
    if message:
        return AppError(fallback.code, f"Gmail refused this: {message}", status_code=502)
    return fallback


def _raw_message(*, to: str, subject: str, body: str) -> str:
    # No From header: Gmail stamps the connected mailbox's own address, and
    # it rejects a draft claiming to be from anyone else.
    message = EmailMessage()
    message["To"] = _header_safe(to)
    message["Subject"] = _header_safe(subject)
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
            raise _UNREACHABLE from exc

    if response.status_code in (401, 403):
        logger.warning("gmail refused the draft: %s %s", response.status_code, response.text)
        raise _refusal(response, _DRAFT_FAILED)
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


async def send_message(
    access_token: str, *, to: str, subject: str, body: str, thread_id: str | None = None
) -> GmailSend:
    """Irreversible the moment Gmail accepts it. Gmail's own "Undo Send" is a
    delay in its web client, not a server feature, so there is nothing to
    call to take this back - the confirm step in the UI is the only guard."""
    raw = _raw_message(to=to, subject=subject, body=body)

    async with _client() as client:
        try:
            response = await client.post(
                _SEND_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                # A follow-up joins the first message's thread in the sender's mailbox.
                json={"raw": raw, **({"threadId": thread_id} if thread_id else {})},
            )
        except httpx.HTTPError as exc:
            raise _UNREACHABLE from exc

    if response.status_code in (401, 403):
        logger.warning("gmail refused the send: %s %s", response.status_code, response.text)
        raise _refusal(response, _SEND_FAILED)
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


async def mailbox_address(access_token: str) -> str | None:
    """The connected mailbox's own address, for addressing a Gmail deep link
    at the right account. None on any failure: this decorates a draft that
    has already been created, so it must never be the reason one fails."""
    async with _client() as client:
        try:
            response = await client.get(
                _PROFILE_URL, headers={"Authorization": f"Bearer {access_token}"}
            )
        except httpx.HTTPError:
            return None

    if response.status_code != 200:
        logger.warning("gmail profile lookup failed: %s", response.status_code)
        return None
    return response.json().get("emailAddress")


async def thread_activity(
    access_token: str, *, thread_id: str, own_address: str, recipient: str | None, since: datetime
) -> ThreadActivity | None:
    """What came back in a thread since `since`, read from headers only
    (utils/mail_headers.py). None when it can't be told: a mailbox connected
    before reply tracking has no metadata permission, and a failure is not an
    answer."""
    params = [("format", "metadata"), *(("metadataHeaders", h) for h in mail_headers.WANTED)]
    async with _client() as client:
        try:
            response = await client.get(
                _THREAD_URL.format(thread_id=thread_id),
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
            )
        except httpx.HTTPError:
            return None
    if response.status_code != 200:
        return None
    activity = ThreadActivity()
    earliest = since.timestamp() * 1000
    for message in response.json().get("messages", []):
        stamp = message.get("internalDate")
        if stamp is not None and int(stamp) < earliest:
            continue
        headers = {
            h.get("name", "").lower(): h.get("value", "")
            for h in (message.get("payload") or {}).get("headers") or []
        }
        kind = mail_headers.classify(headers, own_address=own_address)
        if kind == "reply":
            activity.replied = True
        elif kind == "own" and "DRAFT" not in message.get("labelIds", []):
            activity.answered = True
        elif kind == "bounce" and mail_headers.bounced_for(headers, recipient):
            activity.bounced = True
    return activity
