from __future__ import annotations

import logging
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from app.schemas.onboarding import FoundRow

logger = logging.getLogger(__name__)

SOURCE_NAME = "Your GitHub profile"
_API = "https://api.github.com"
_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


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


def _website(blog: str | None) -> str | None:
    if not blog or not blog.strip():
        return None
    blog = blog.strip()
    return blog if urlsplit(blog).scheme else f"https://{blog}"


async def read(http: httpx.AsyncClient, email: str) -> list[FoundRow]:
    """The profile whose public email is this address. Only one exact match counts:
    two accounts claiming the same address is not someone we can name."""
    try:
        found = await http.get(
            f"{_API}/search/users",
            params={"q": f"{email.strip().lower()} in:email", "per_page": 2},
            headers=_HEADERS,
        )
        if found.status_code != 200:
            return []
        body = found.json()
        items = body.get("items") or []
        if body.get("total_count") != 1 or len(items) != 1 or not items[0].get("login"):
            return []
        detail = await http.get(f"{_API}/users/{items[0]['login']}", headers=_HEADERS)
        if detail.status_code != 200:
            return []
        user = detail.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("onboarding lookup: github gave nothing (%s)", type(exc).__name__)
        return []
    url = str(user.get("html_url") or "")
    public_email = (user.get("email") or "").strip().lower()
    if not url or (public_email and public_email != email.strip().lower()):
        return []
    now = datetime.now(UTC)
    company = (user.get("company") or "").lstrip("@").strip()
    rows = [
        _row("name", user.get("name"), url, now),
        _row("company", company, url, now),
        _row("location", user.get("location"), url, now),
        _row("github", url, url, now),
        _row("website", _website(user.get("blog")), url, now),
        _row(
            "x",
            f"https://x.com/{user['twitter_username']}" if user.get("twitter_username") else None,
            url,
            now,
        ),
    ]
    return [r for r in rows if r is not None]
