"""The one client for Polar's API, and the check that a webhook really came from Polar."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
from collections.abc import Mapping
from contextlib import suppress
from typing import Any

import httpx

from app.core.errors import AppError
from app.core.settings import settings
from app.utils.http_client import get_client

logger = logging.getLogger(__name__)

_BASE = {"sandbox": "https://sandbox-api.polar.sh", "production": "https://api.polar.sh"}
# The webhook endpoint in Polar must be set to this version too.
API_VERSION = "2026-10"
_TIMEOUT_SECONDS = 15.0
_MAX_CLOCK_DRIFT_SECONDS = 300

UNAVAILABLE = AppError(
    "billing_unavailable",
    "Payments are not available right now. Nothing was charged. Try again in a few minutes.",
    status_code=503,
)


async def _call(method: str, path: str, json: dict[str, Any] | None = None) -> httpx.Response:
    token = settings.polar_access_token.get_secret_value()
    if not token:
        raise UNAVAILABLE
    try:
        return await get_client().request(
            method,
            f"{_BASE[settings.polar_server]}{path}",
            json=json,
            headers={
                "Authorization": f"Bearer {token}",
                "Polar-Version": API_VERSION,
                "Accept": "application/json",
            },
            timeout=_TIMEOUT_SECONDS,
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:
        logger.warning("polar unreachable: %s", type(exc).__name__)
        raise UNAVAILABLE from exc


async def _created(path: str, json: dict[str, Any], field: str) -> str:
    response = await _call("POST", path, json)
    value = response.json().get(field) if response.status_code == 201 else None
    if not value:
        logger.warning("polar refused %s: %s", path, response.status_code)
        raise UNAVAILABLE
    return str(value)


async def create_checkout(body: dict[str, Any]) -> str:
    return await _created("/v1/checkouts/", body, "url")


async def create_portal_session(customer_id: str) -> str:
    return await _created(
        "/v1/customer-sessions/", {"customer_id": customer_id}, "customer_portal_url"
    )


async def revoke_subscription(subscription_id: str) -> None:
    """Ends it now. One that is already gone or already ended counts as done."""
    response = await _call("DELETE", f"/v1/subscriptions/{subscription_id}")
    if response.status_code in (200, 204, 404):
        return
    if response.status_code == 403 and "AlreadyCanceled" in response.text:
        return
    logger.warning("polar did not end a subscription: %s", response.status_code)
    raise UNAVAILABLE


def is_signed(body: bytes, headers: Mapping[str, str]) -> bool:
    """Standard Webhooks: HMAC-SHA256 over id, timestamp and the raw body."""
    secret = settings.polar_webhook_secret.get_secret_value()
    message_id = headers.get("webhook-id", "")
    timestamp = headers.get("webhook-timestamp", "")
    if not (secret and message_id and timestamp.isascii() and timestamp.isdigit()):
        return False
    if abs(time.time() - int(timestamp)) > _MAX_CLOCK_DRIFT_SECONDS:
        return False
    # Secrets made before September 2026, and the Polar CLI's, are used as plain text.
    keys = [secret.encode()]
    with suppress(ValueError):
        keys.append(base64.b64decode(secret.removeprefix("whsec_"), validate=True))
    signed = f"{message_id}.{timestamp}.".encode() + body
    expected = [
        b"v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())
        for key in keys
        if key
    ]
    return any(
        hmac.compare_digest(one, candidate.encode())
        for one in expected
        for candidate in headers.get("webhook-signature", "").split()
    )
