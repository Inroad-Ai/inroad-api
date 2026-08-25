"""Tool 2: recent news, blended from four sources - Google News RSS (general
web coverage), a second Google query restricted to a curated regional outlet
allowlist (site:), GDELT's free global news index, and Hacker News discussion
threads. Google News alone under-covers small companies and non-US markets;
the other three each fill in a different gap rather than just adding volume.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus
from xml.etree import ElementTree

import httpx

from app.core.config import settings
from app.schemas.dossier import NewsItem, NewsResult
from app.utils.domain import company_name
from app.utils.http_client import get_client, retry_on_transient_connection_error

# Keyed off the domain's ccTLD. A generic web/HN search rarely surfaces a
# regional startup's own press - forcing in a small allowlist of outlets
# that actually cover that market beats hoping a generic search ranks them.
_GCC_TLDS = (".qa", ".ae", ".sa", ".kw", ".om", ".bh")
_REGIONAL_OUTLETS: dict[str, tuple[str, ...]] = {
    "gcc": ("zawya.com", "wamda.com", "magnitt.com"),
    "default": ("techcrunch.com", "venturebeat.com"),
}


def _regional_outlets(domain: str) -> tuple[str, ...]:
    if domain.endswith(_GCC_TLDS):
        return _REGIONAL_OUTLETS["gcc"]
    return _REGIONAL_OUTLETS["default"]


@dataclass
class _RawItem:
    title: str
    link: str | None
    source: str | None
    raw_published: str | None
    published_at: datetime | None


def _text(node: ElementTree.Element | None) -> str | None:
    if node is None or node.text is None:
        return None
    value = node.text.strip()
    return value or None


def _parse_rfc822(raw: str | None) -> datetime | None:
    """RSS pubDate is RFC 822 ("Tue, 04 Aug 2026 09:00:00 GMT"). None for
    anything unparseable - an article with an unreadable date still ran, it
    just sorts after every dated one rather than being dropped."""
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    # A feed that omits the offset (rare, but not disallowed by RFC 822)
    # would otherwise crash the sort below comparing naive against aware.
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _parse_iso8601(raw: str | None) -> datetime | None:
    """Algolia's created_at is ISO 8601 ("2026-08-04T09:00:00.000Z")."""
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _parse_gdelt_date(raw: str | None) -> datetime | None:
    """GDELT's seendate is compact UTC ("20260804T090000Z")."""
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _format_published(dt: datetime | None) -> str | None:
    """One display format across every source - each one's raw date string
    is in a different format, which would look like a bug sitting side by
    side in the same list."""
    return dt.strftime("%b %d, %Y") if dt else None


def _parse_google_items(xml: str) -> list[_RawItem]:
    root = ElementTree.fromstring(xml)
    items: list[_RawItem] = []
    for item in root.iter("item"):
        title = _text(item.find("title"))
        if not title:
            continue
        pub_date = _text(item.find("pubDate"))
        items.append(
            _RawItem(
                title=title,
                link=_text(item.find("link")),
                source=_text(item.find("source")),
                raw_published=pub_date,
                published_at=_parse_rfc822(pub_date),
            )
        )
    return items


def _parse_hn_hits(payload: dict) -> list[_RawItem]:
    items: list[_RawItem] = []
    for hit in payload.get("hits") or []:
        title = hit.get("title")
        object_id = hit.get("objectID")
        if not title or not object_id:
            continue
        created_at = hit.get("created_at")
        items.append(
            _RawItem(
                title=title,
                # The discussion, not the linked article - the thread itself
                # (points, comments) is the actual HN signal, and every hit
                # has one even when it has no external url (Ask HN, self
                # posts).
                link=f"https://news.ycombinator.com/item?id={object_id}",
                source="Hacker News",
                raw_published=created_at,
                published_at=_parse_iso8601(created_at),
            )
        )
    return items


def _parse_gdelt_articles(payload: dict) -> list[_RawItem]:
    items: list[_RawItem] = []
    for article in payload.get("articles") or []:
        title = article.get("title")
        url = article.get("url")
        if not title or not url:
            continue
        seen_date = article.get("seendate")
        items.append(
            _RawItem(
                title=title,
                link=url,
                source=article.get("domain"),
                raw_published=seen_date,
                published_at=_parse_gdelt_date(seen_date),
            )
        )
    return items


async def _fetch_hn_items(query: str, client: httpx.AsyncClient) -> list[_RawItem]:
    """Best-effort: Algolia being slow, down, or returning something
    unparseable means zero HN items, not a failed news fetch - Google News
    is the primary source here."""
    try:
        response = await client.get(
            settings.hn_search_api,
            params={"query": query, "tags": "story", "hitsPerPage": settings.max_news_items},
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return []
    return _parse_hn_hits(payload)


async def _fetch_gdelt_items(query: str, client: httpx.AsyncClient) -> list[_RawItem]:
    """Best-effort, same reasoning as HN: GDELT is a bonus source, not the
    one this tool depends on."""
    now = datetime.now(UTC)
    try:
        response = await client.get(
            settings.gdelt_search_api,
            params={
                "query": query,
                "mode": "artlist",
                "format": "json",
                "sort": "datedesc",
                "maxrecords": settings.max_news_items,
                "startdatetime": (now - timedelta(days=365)).strftime("%Y%m%d%H%M%S"),
                "enddatetime": now.strftime("%Y%m%d%H%M%S"),
            },
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return []
    return _parse_gdelt_articles(payload)


async def _fetch_regional_items(url: str, client: httpx.AsyncClient) -> list[_RawItem]:
    """Best-effort, same reasoning as HN and GDELT: this is a second, more
    targeted Google query, and a hiccup on it must not fail the whole fetch
    the way one on the primary query should."""
    try:
        response = await client.get(url, headers={"Accept": "application/rss+xml"})
        response.raise_for_status()
        return _parse_google_items(response.text)
    except (httpx.HTTPError, ElementTree.ParseError):
        return []


def _title_mentions(title: str, domain: str, name: str) -> bool:
    """HN and GDELT's own search is typo-tolerant/fuzzy, unlike Google's
    quoted-phrase query - live testing turned up "PostHog" fuzzy-matching
    "PostgreSQL" HN posts, and titles that never mention the company at all
    (the match was in the post body or a linked url instead). Requiring the
    literal domain or name in the title is a cheap, source-agnostic backstop:
    it's what's actually shown to the user, so if the company isn't even
    named there, the story isn't a fit for a "recent news" section regardless
    of why the underlying search matched it."""
    lowered = title.lower()
    return domain.lower() in lowered or name.lower() in lowered


def _merge(query: str, domain: str, name: str, items: list[_RawItem]) -> NewsResult:
    """Combined ordering across sources blends relevance with recency, and a
    story covered by more than one source shows up more than once - neither
    of which is what a "recent news" section should hand back. Every item is
    filtered to ones that actually name the company, deduplicated by title,
    and sorted newest-first before the cap is applied, so the N items kept
    are the N most recent distinct, on-topic stories across every source,
    not whichever N happened to be listed first."""
    seen_titles: set[str] = set()
    deduped: list[_RawItem] = []
    for raw in items:
        if not _title_mentions(raw.title, domain, name):
            continue
        key = raw.title.strip().lower()
        if key in seen_titles:
            continue
        seen_titles.add(key)
        deduped.append(raw)

    deduped.sort(
        key=lambda raw: (
            raw.published_at is not None,
            raw.published_at or datetime.min.replace(tzinfo=UTC),
        ),
        reverse=True,
    )

    result_items = [
        NewsItem(
            title=raw.title,
            link=raw.link,
            source=raw.source,
            published=_format_published(raw.published_at) or raw.raw_published,
        )
        for raw in deduped[: settings.max_news_items]
    ]
    return NewsResult(query=query, count=len(result_items), items=result_items)


@retry_on_transient_connection_error
async def fetch_news(domain: str, client: httpx.AsyncClient | None = None) -> NewsResult:
    """Search recent headlines, a regional outlet allowlist, GDELT, and
    Hacker News discussion for the company behind `domain`."""
    client = client or get_client()
    name = company_name(domain)
    # The quoted domain anchors on articles that actually name the company's
    # site; "<Name> company" catches the rest while filtering out the homonym
    # noise a bare name pulls in (searching "Stripe" alone returns college
    # football "stripe out" games). when:1y is a Google search operator, not
    # a search term - it applies to the whole query regardless of where it
    # sits relative to the OR, and keeps a years-old article that still
    # ranks well for the name out of a "recent news" section.
    query = f'"{domain}" OR "{name}" company when:1y'
    url = settings.news_rss_template.format(query=quote_plus(query))

    site_filter = " OR ".join(f"site:{outlet}" for outlet in _regional_outlets(domain))
    regional_query = f'"{name}" ({site_filter}) when:1y'
    regional_url = settings.news_rss_template.format(query=quote_plus(regional_query))

    gdelt_query = f'"{domain}" OR "{name}"'

    # The primary Google request is the only one not wrapped in its own
    # best-effort try/except (see the three _fetch_* helpers above), so it's
    # the only one whose failure reaches the retry decorator on this function.
    google_response, regional_items, hn_items, gdelt_items = await asyncio.gather(
        client.get(url, headers={"Accept": "application/rss+xml"}),
        _fetch_regional_items(regional_url, client),
        _fetch_hn_items(name, client),
        _fetch_gdelt_items(gdelt_query, client),
    )
    google_response.raise_for_status()
    google_items = _parse_google_items(google_response.text)

    return _merge(query, domain, name, [*google_items, *regional_items, *hn_items, *gdelt_items])
