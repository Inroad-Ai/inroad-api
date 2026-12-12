from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from html import unescape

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


async def read(http: httpx.AsyncClient, url: str) -> list[FoundRow]:
    """What a person's own site says about itself. The client must be the public-web
    one, since the address came from a profile and could point anywhere."""
    try:
        response = await http.get(url, headers={"Accept": "text/html"})
    except httpx.HTTPError as exc:
        logger.info("onboarding lookup: website gave nothing (%s)", type(exc).__name__)
        return []
    if response.status_code != 200 or "html" not in response.headers.get("content-type", ""):
        return []
    text = description_of(response.text)
    if not text:
        return []
    return [
        FoundRow(
            key="about",
            value=text,
            source="public",
            source_name=SOURCE_NAME,
            source_url=str(response.url),
            read_at=datetime.now(UTC),
        )
    ]
