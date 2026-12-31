"""What a company's own home page says about it: icon, one line, social pages,
where it is and when it started. Read from tags the site publishes for search
engines; nothing is guessed, and what is not there stays empty. Pure."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from app.pipelines.founder_customers.schemas.facts import CompanyFacts, SocialKind, SocialLink

_ICONS = ("apple-touch-icon", "icon")
_ORGANIZATIONS = ("Organization", "Corporation", "LocalBusiness", "NGO", "OnlineBusiness")
_MAX_TEXT = 300
_YEAR = re.compile(r"\b(1[89]\d{2}|20\d{2})\b")
# The first path part of a page that is not a profile.
_NOT_PROFILES = frozenset(
    {
        "share", "sharer", "sharer.php", "intent", "home", "hashtag", "search", "login", "p",
        "explore", "watch", "tr", "plugins", "dialog", "privacy", "about", "policies", "status",
        "reel", "groups", "events", "embed", "feed", "shareArticle", "i",
    }
)  # fmt: skip


def social_kind(url: str) -> SocialKind | None:
    host = (urlsplit(url).hostname or "").casefold().removeprefix("www.")
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        return "linkedin"
    return {
        "x.com": "x",
        "twitter.com": "x",
        "facebook.com": "facebook",
        "instagram.com": "instagram",
        "github.com": "github",
        "youtube.com": "youtube",
    }.get(host)  # type: ignore[return-value]


def social_link(url: str | None) -> SocialLink | None:
    """A profile page on a site we know, or nothing: a share button or a post
    is not the company's page."""
    text = (url or "").strip()
    try:
        parts = urlsplit(text)
        kind = social_kind(text)
    except ValueError:
        return None
    path = [part for part in parts.path.split("/") if part]
    if parts.scheme not in ("http", "https") or kind is None or not path:
        return None
    if path[0] in _NOT_PROFILES or (kind == "linkedin" and len(path) < 2):
        return None
    if kind == "linkedin" and path[0] not in ("company", "school", "in", "showcase"):
        return None
    if kind == "github" and len(path) > 1:
        return None
    return SocialLink(kind=kind, url=f"https://{parts.netloc}{parts.path}".rstrip("/")[:500])


def links_from(urls: Iterator[str] | list[str]) -> list[SocialLink]:
    """The first page of each kind."""
    found: dict[str, SocialLink] = {}
    for url in urls:
        link = social_link(url)
        if link is not None:
            found.setdefault(link.kind, link)
    return list(found.values())


def _organizations(soup: BeautifulSoup) -> Iterator[dict[str, Any]]:
    """The organizations in the page's structured data (schema.org)."""
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            waiting = [json.loads(tag.string or "")]
        except (ValueError, RecursionError):
            continue
        while waiting:
            item = waiting.pop(0)
            if isinstance(item, list):
                waiting.extend(item[:50])
            elif isinstance(item, dict):
                kinds = item.get("@type")
                kinds = kinds if isinstance(kinds, list) else [kinds]
                if any(kind in _ORGANIZATIONS for kind in kinds):
                    yield item
                if isinstance(item.get("@graph"), list):
                    waiting.extend(item["@graph"][:50])


def _text(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return text[:_MAX_TEXT] or None


def _place(value: Any) -> str | None:
    address = value[0] if isinstance(value, list) and value else value
    if not isinstance(address, dict):
        return None
    parts = [
        _text(address.get(key)) for key in ("addressLocality", "addressRegion", "addressCountry")
    ]
    named = list(dict.fromkeys(part for part in parts if part))
    return ", ".join(named) or None


def _meta(soup: BeautifulSoup, *names: str) -> str | None:
    for name in names:
        tag = soup.find("meta", attrs={"name": name}) or soup.find("meta", attrs={"property": name})
        text = _text(tag.get("content")) if tag else None
        if text:
            return text
    return None


def _icon(soup: BeautifulSoup, base: str) -> str | None:
    """The square mark. A share picture is a banner, so it is not used."""
    icons: dict[str, str] = {}
    for tag in soup.find_all("link", href=True):
        rel = " ".join(tag.get("rel") or []).casefold()
        kind = next((name for name in _ICONS if name in rel and "mask" not in rel), None)
        if kind:
            icons.setdefault(kind, tag["href"].strip())
    href = next((icons[kind] for kind in _ICONS if kind in icons), None)
    try:
        url = urljoin(base, href) if href else None
    except ValueError:
        return None
    return url if url and url.startswith("https://") and len(url) <= 1000 else None


def _name(soup: BeautifulSoup, organization: dict[str, Any]) -> str | None:
    named = _text(organization.get("name")) or _meta(soup, "og:site_name", "application-name")
    if named:
        return named
    title = _text(soup.title.string) if soup.title and soup.title.string else None
    # "Acme | The dashboard for bakeries": the name is one side of the bar.
    return min(re.split(r"\s+[|\-\u2013\u2014:]\s+", title), key=len) if title else None


def read_facts(html: str, url: str) -> CompanyFacts:
    soup = BeautifulSoup(html, "html.parser")
    organization = next(_organizations(soup), {})
    same_as = organization.get("sameAs")
    named = [same_as] if isinstance(same_as, str) else same_as if isinstance(same_as, list) else []
    anchors = [tag["href"] for tag in soup.find_all("a", href=True)]
    year = _YEAR.search(str(organization.get("foundingDate") or ""))
    return CompanyFacts(
        name=_name(soup, organization),
        about=_meta(soup, "description", "og:description", "twitter:description"),
        logo_url=_icon(soup, url),
        industry=_text(organization.get("industry")),
        place=_place(organization.get("address")),
        founded=int(year.group(1)) if year else None,
        links=links_from([link for link in [*named, *anchors] if isinstance(link, str)]),
    )
