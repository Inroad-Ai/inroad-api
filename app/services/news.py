"""Tool 2: recent news, via the Google News RSS endpoint (no API key needed)."""

from __future__ import annotations

from typing import Optional
from urllib.parse import quote_plus
from xml.etree import ElementTree

import httpx

from app.core.config import settings
from app.schemas.dossier import NewsItem, NewsResult
from app.utils.domain import company_name
from app.utils.http_client import get_client, retry_on_transient_connection_error


def _text(node: Optional[ElementTree.Element]) -> Optional[str]:
    if node is None or node.text is None:
        return None
    value = node.text.strip()
    return value or None


def parse_rss(query: str, xml: str) -> NewsResult:
    root = ElementTree.fromstring(xml)
    items: list[NewsItem] = []

    for item in root.iter("item"):
        title = _text(item.find("title"))
        if not title:
            continue
        items.append(
            NewsItem(
                title=title,
                link=_text(item.find("link")),
                source=_text(item.find("source")),
                published=_text(item.find("pubDate")),
            )
        )
        if len(items) >= settings.max_news_items:
            break

    return NewsResult(query=query, count=len(items), items=items)


@retry_on_transient_connection_error
async def fetch_news(
    domain: str, client: Optional[httpx.AsyncClient] = None
) -> NewsResult:
    """Search recent headlines for the company behind `domain`."""
    client = client or get_client()
    name = company_name(domain)
    # The quoted domain anchors on articles that actually name the company's
    # site; "<Name> company" catches the rest while filtering out the homonym
    # noise a bare name pulls in (searching "Stripe" alone returns college
    # football "stripe out" games).
    query = f'"{domain}" OR "{name}" company'
    url = settings.news_rss_template.format(query=quote_plus(query))

    response = await client.get(url, headers={"Accept": "application/rss+xml"})
    response.raise_for_status()
    return parse_rss(query, response.text)
