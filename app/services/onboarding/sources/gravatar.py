from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.settings import settings
from app.schemas.onboarding import FoundRow

logger = logging.getLogger(__name__)

SOURCE_NAME = "Your Gravatar profile"
_API = "https://api.gravatar.com/v3/profiles/"
_ACCOUNT_KEYS = {
    "github": "github",
    "x": "x",
    "twitter": "x",
    "youtube": "youtube",
    "threads": "threads",
}


def profile_hash(email: str) -> str:
    """Gravatar looks profiles up by this hash, so the address itself is never sent."""
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def _row(key: str, value: str | None, url: str, now: datetime) -> FoundRow | None:
    if not value or not value.strip():
        return None
    return FoundRow(
        key=key,
        value=value.strip(),
        source="public",
        source_name=SOURCE_NAME,
        source_url=url,
        read_at=now,
    )


# Job title, company and location are free text people set once and forget, so only
# the name and the accounts they linked are read.
def rows_from(profile: dict[str, Any], now: datetime) -> list[FoundRow]:
    url = str(profile.get("profile_url") or "")
    if not url:
        return []
    rows = [
        _row("name", profile.get("display_name"), url, now),
    ]
    for account in profile.get("verified_accounts") or []:
        key = _ACCOUNT_KEYS.get(str(account.get("service_type", "")).lower())
        if key:
            rows.append(_row(key, account.get("url"), url, now))
    links = profile.get("link_urls") or profile.get("links") or []
    if links:
        first = links[0]
        rows.append(
            _row("website", first.get("url") if isinstance(first, dict) else first, url, now)
        )
    return [r for r in rows if r is not None]


async def read(http: httpx.AsyncClient, email: str) -> list[FoundRow]:
    """What the person published on their own Gravatar profile, if they have one."""
    headers = {"Accept": "application/json"}
    if settings.gravatar_api_key:
        headers["Authorization"] = f"Bearer {settings.gravatar_api_key}"
    try:
        response = await http.get(_API + profile_hash(email), headers=headers)
    except httpx.HTTPError as exc:
        logger.info("onboarding lookup: gravatar unreachable (%s)", type(exc).__name__)
        return []
    if response.status_code != 200:
        return []
    try:
        return rows_from(response.json(), datetime.now(UTC))
    except ValueError:
        return []
