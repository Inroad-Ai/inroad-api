from __future__ import annotations

import logging
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from app.core.settings import settings
from app.schemas.onboarding import FoundRow
from app.schemas.resume import ProjectEntry

logger = logging.getLogger(__name__)

SOURCE_NAME = "Your GitHub profile"
_API = "https://api.github.com"
_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
_MAX_PROJECTS = 6


def _headers() -> dict[str, str]:
    if not settings.github_token:
        return _HEADERS
    return {**_HEADERS, "Authorization": f"Bearer {settings.github_token}"}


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
        headers=_headers(),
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
        headers=_headers(),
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
        detail = await http.get(f"{_API}/users/{login}", headers=_headers())
        if detail.status_code != 200:
            return []
        user = detail.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("onboarding lookup: github gave nothing (%s)", type(exc).__name__)
        return []
    rows = profile_rows(user, email)
    return rows + await _linkedin_rows(http, login, rows)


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
        detail = await http.get(f"{_API}/users/{login}", headers=_headers())
        if detail.status_code != 200:
            return []
        rows = profile_rows(detail.json())
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("onboarding lookup: github profile gave nothing (%s)", type(exc).__name__)
        return []
    return rows + await _linkedin_rows(http, login, rows)


def _linkedin_url(value: object) -> str | None:
    parts = urlsplit(str(value or ""))
    host = (parts.hostname or "").lower()
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return None
    segments = [s for s in parts.path.split("/") if s]
    if len(segments) < 2 or segments[0].lower() != "in":
        return None
    return f"https://www.linkedin.com/in/{segments[1]}"


async def _get_list(http: httpx.AsyncClient, url: str, **params: object) -> list[dict]:
    """A list endpoint's items, or nothing: these are extras that must not lose the profile."""
    try:
        response = await http.get(url, params=params or None, headers=_headers())
        body = response.json() if response.status_code == 200 else []
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("onboarding lookup: github list gave nothing (%s)", type(exc).__name__)
        return []
    return [item for item in body if isinstance(item, dict)] if isinstance(body, list) else []


async def _linkedin_rows(
    http: httpx.AsyncClient, login: str, rows: list[FoundRow]
) -> list[FoundRow]:
    """The LinkedIn link the person added to their own GitHub profile."""
    source = next((row.source_url for row in rows if row.key == "github"), None)
    if source is None:
        return []
    for account in await _get_list(http, f"{_API}/users/{login}/social_accounts"):
        url = _linkedin_url(account.get("url"))
        row = _row("linkedin", url, source, datetime.now(UTC))
        if row is not None:
            return [row]
    return []


async def read_extras(http: httpx.AsyncClient, login: str) -> tuple[list[ProjectEntry], str | None]:
    """The person's own public repositories, best first, and their picture. Only for a
    profile already known to be theirs."""
    repos = await _get_list(
        http, f"{_API}/users/{login}/repos", type="owner", sort="pushed", per_page=100
    )
    own = [
        repo
        for repo in repos
        if not (repo.get("fork") or repo.get("archived") or repo.get("private"))
        and repo.get("description")
        and str(repo.get("name", "")).lower() != login.lower()
    ]
    own.sort(key=lambda repo: repo.get("stargazers_count") or 0, reverse=True)
    projects = [
        ProjectEntry(
            name=str(repo.get("name"))[:200],
            description=str(repo.get("description"))[:500],
            url=repo.get("html_url"),
            live_url=_website(repo.get("homepage")),
        )
        for repo in own[:_MAX_PROJECTS]
    ]
    try:
        detail = await http.get(f"{_API}/users/{login}", headers=_headers())
        avatar = detail.json().get("avatar_url") if detail.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        avatar = None
    return projects, avatar
