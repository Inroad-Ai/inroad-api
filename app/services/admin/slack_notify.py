"""Best-effort operational alert delivery; never a dependency of an action."""

from __future__ import annotations

import logging

import httpx

from app.core.settings import settings

logger = logging.getLogger(__name__)


async def notify(text: str) -> None:
    webhook = settings.admin_slack_webhook_url.get_secret_value()
    if not webhook:
        return
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            response = await client.post(webhook, json={"text": text})
            response.raise_for_status()
    except httpx.HTTPError:
        logger.warning("admin.slack_notification_failed")
