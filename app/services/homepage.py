"""Tool 1: fetch and summarise the company homepage."""

from __future__ import annotations

from typing import Optional

import httpx
from bs4 import BeautifulSoup

from app.core.config import settings
from app.schemas.dossier import HomepageResult
from app.utils.domain import homepage_url
from app.utils.http_client import get_client


def _meta_description(soup: BeautifulSoup) -> Optional[str]:
    for attrs in (
        {"name": "description"},
        {"property": "og:description"},
        {"name": "twitter:description"},
    ):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            return tag["content"].strip()[:500]
    return None


def parse_homepage(url: str, response: httpx.Response) -> HomepageResult:
    """Pure-ish parsing step, split out so tests can exercise it directly."""
    html = response.text[: settings.max_homepage_bytes]
    soup = BeautifulSoup(html, "html.parser")

    for junk in soup(["script", "style", "noscript"]):
        junk.decompose()

    title = soup.title.string.strip() if soup.title and soup.title.string else None
    headings = [
        h.get_text(" ", strip=True)
        for h in soup.find_all(["h1", "h2"], limit=8)
        if h.get_text(strip=True)
    ]
    text = soup.get_text(" ", strip=True)

    return HomepageResult(
        url=url,
        final_url=str(response.url),
        status_code=response.status_code,
        title=title[:300] if title else None,
        description=_meta_description(soup),
        headings=headings,
        word_count=len(text.split()),
    )


async def fetch_homepage(
    domain: str, client: Optional[httpx.AsyncClient] = None
) -> HomepageResult:
    """GET https://<domain>/ and pull out title, description and headings.

    Raises on network failure or a non-2xx status; the orchestrator is the one
    that decides what a failure means for the dossier.
    """
    client = client or get_client()
    url = homepage_url(domain)
    response = await client.get(url)
    response.raise_for_status()
    return parse_homepage(url, response)
