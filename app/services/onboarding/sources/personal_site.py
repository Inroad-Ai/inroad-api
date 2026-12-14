from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from html import unescape
from urllib.parse import urlsplit

import httpx

from app.schemas.onboarding import FoundRow

logger = logging.getLogger(__name__)

SOURCE_NAME = "Your website"
_MAX_BYTES = 200_000
_META = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_ATTR = re.compile(r"""([a-zA-Z:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def description_of(html: str) -> str | None:
    """The page's own description, from its meta tags. Nothing is inferred."""
    found: dict[str, str] = {}
    for tag in _META.findall(html[:_MAX_BYTES]):
        attrs = {m[0].lower(): (m[1] or m[2]) for m in _ATTR.findall(tag)}
        name = (attrs.get("name") or attrs.get("property") or "").lower()
        if name in {"description", "og:description"} and attrs.get("content"):
            found.setdefault(name, unescape(attrs["content"]).strip())
    return found.get("description") or found.get("og:description") or None


_SOCIAL_DOMAINS = (
    "linkedin.com",
    "lnkd.in",
    "x.com",
    "twitter.com",
    "youtube.com",
    "youtu.be",
    "threads.net",
    "threads.com",
    "facebook.com",
    "instagram.com",
)


def is_social(url: str) -> bool:
    """A social profile, subdomains included. Those are kept as links, never opened."""
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith(f".{d}") for d in _SOCIAL_DOMAINS)


async def fetch(http: httpx.AsyncClient, url: str) -> tuple[str, str] | None:
    """The page's HTML and its final address. The client must be the public-web one,
    since the address came from a profile and could point anywhere."""
    if is_social(url):
        return None
    try:
        response = await http.get(url, headers={"Accept": "text/html"})
    except httpx.HTTPError as exc:
        logger.info("onboarding lookup: website gave nothing (%s)", type(exc).__name__)
        return None
    if is_social(str(response.url)):
        return None
    if response.status_code != 200 or "html" not in response.headers.get("content-type", ""):
        return None
    return response.text[:_MAX_BYTES], str(response.url)


def about_row(html: str, url: str) -> FoundRow | None:
    text = description_of(html)
    if not text:
        return None
    return FoundRow(
        key="about",
        value=text,
        source="public",
        source_name=SOURCE_NAME,
        source_url=url,
        read_at=datetime.now(UTC),
    )


async def read(http: httpx.AsyncClient, url: str) -> list[FoundRow]:
    """What a person's own site says about itself in its description tag."""
    page = await fetch(http, url)
    row = about_row(*page) if page else None
    return [row] if row else []
