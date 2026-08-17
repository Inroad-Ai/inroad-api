"""Thin wrapper over Olostep: the only path to sources that block plain HTTP
(LinkedIn, Indeed, Glassdoor). Two operations, matching what the rest of the
research pipeline needs - nothing else here yet."""

from __future__ import annotations

import json
from typing import Optional

import httpx
from pydantic import BaseModel

from app.core.config import settings
from app.utils.http_client import get_client


class OlostepError(Exception):
    """Raised on any Olostep failure: non-2xx, or a response missing the
    field we asked for. Callers treat this like any other tool failure -
    caught, recorded, and the dossier comes back partial."""


class SearchHit(BaseModel):
    url: str
    title: Optional[str] = None
    description: Optional[str] = None


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.olostep_api_key}"}


async def scrape(url: str, client: Optional[httpx.AsyncClient] = None) -> str:
    """Rendered markdown content of `url`. Raises OlostepError on failure."""
    client = client or get_client()
    response = await client.post(
        f"{settings.olostep_base_url}/scrapes",
        headers=_auth_headers(),
        json={"url_to_scrape": url, "formats": ["markdown"]},
        timeout=settings.olostep_timeout,
    )
    response.raise_for_status()
    markdown = response.json().get("result", {}).get("markdown_content")
    if not markdown:
        raise OlostepError(f"Olostep scrape of {url!r} returned no markdown content")
    return markdown


async def search(query: str, client: Optional[httpx.AsyncClient] = None) -> list[SearchHit]:
    """Result hits for `query` - url, title, description - in the order
    Olostep returned them."""
    client = client or get_client()
    response = await client.post(
        f"{settings.olostep_base_url}/searches",
        headers=_auth_headers(),
        json={"query": query},
        timeout=settings.olostep_timeout,
    )
    response.raise_for_status()
    # result.json_content is a JSON-encoded string, not a nested object -
    # that's Olostep's actual response shape, confirmed against the live API.
    raw = response.json().get("result", {}).get("json_content")
    if not raw:
        raise OlostepError(f"Olostep search for {query!r} returned no results")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OlostepError(f"Olostep search for {query!r} returned malformed JSON") from exc

    return [
        SearchHit(url=link["url"], title=link.get("title"), description=link.get("description"))
        for link in parsed.get("links", [])
        if link.get("url")
    ]
