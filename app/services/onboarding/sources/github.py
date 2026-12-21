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


async def _login_by_public_email(http: httpx.AsyncClient, email: str) -> str | None:
    found = await http.get(
        f"{_API}/search/users",
        params={"q": f"{email} in:email", "per_page": 2},
        headers=_HEADERS,
    )
    if found.status_code != 200:
        return None
    body = found.json()
    items = body.get("items") or []
    if body.get("total_count") != 1 or len(items) != 1:
        return None
    return items[0].get("login")


async def _login_by_commits(http: httpx.AsyncClient, email: str) -> str | None:
    """Commits carry the author's address even when the profile hides it. One account
    across the recent commits is a match; more than one is not someone we can name."""
    found = await http.get(
        f"{_API}/search/commits",
        params={"q": f"author-email:{email}", "per_page": 10},
        headers=_HEADERS,
    )
    if found.status_code != 200:
        return None
    logins = {
        (item.get("author") or {}).get("login") for item in found.json().get("items") or []
    } - {None}
    return logins.pop() if len(logins) == 1 else None


async def read(http: httpx.AsyncClient, email: str) -> list[FoundRow]:
    """The profile that owns this address, by its public email or by commits made with it."""
    email = email.strip().lower()
    try:
        login = await _login_by_public_email(http, email) or await _login_by_commits(http, email)
        if not login:
            return []
        detail = await http.get(f"{_API}/users/{login}", headers=_HEADERS)
        if detail.status_code != 200:
            return []
        user = detail.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("onboarding lookup: github gave nothing (%s)", type(exc).__name__)
        return []
    return profile_rows(user, email)


def profile_rows(user: dict, email: str | None = None) -> list[FoundRow]:
    """Rows from a GitHub user record. With an address, a profile that publishes a
    different one is not this person."""
    url = str(user.get("html_url") or "")
    public_email = (user.get("email") or "").strip().lower()
    if not url or (email and public_email and public_email != email):
        return []
    now = datetime.now(UTC)
    company = (user.get("company") or "").lstrip("@").strip()
    twitter = user.get("twitter_username")
    rows = [
        _row("name", user.get("name"), url, now),
        _row("company", company, url, now),
        _row("location", user.get("location"), url, now),
        _row("github", url, url, now),
        _row("website", _website(user.get("blog")), url, now),
        _row("x", f"https://x.com/{twitter}" if twitter else None, url, now),
        _row("about", user.get("bio"), url, now),
    ]
    return [r for r in rows if r is not None]


async def read_login(http: httpx.AsyncClient, login: str) -> list[FoundRow]:
    """The profile a person pointed us at themselves."""
    try:
        detail = await http.get(f"{_API}/users/{login}", headers=_HEADERS)
        if detail.status_code != 200:
            return []
        return profile_rows(detail.json())
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("onboarding lookup: github profile gave nothing (%s)", type(exc).__name__)
        return []
