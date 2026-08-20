"""Tool 1: fetch and summarise the company homepage."""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.llm.base import BaseLLMProvider
from app.schemas.dossier import HomepageResult
from app.utils.domain import homepage_url
from app.utils.http_client import get_client, retry_on_transient_connection_error

_LINKEDIN_COMPANY_URL = re.compile(
    r"https?://(?:[\w-]+\.)?linkedin\.com/company/[\w-]+/?", re.IGNORECASE
)

# Preference order: a dedicated apple-touch-icon is almost always a clean
# square logo; a generic favicon is usually the same mark at a worse
# resolution; og:image is a last resort - often a full marketing banner,
# not a logo, but better than nothing.
_ICON_RELS = ("apple-touch-icon", "icon", "shortcut icon")

# label -> a substring found in script src / meta tags / markup that page
# actually uses. Best-effort brand fingerprints, not a dependency scan - a
# homepage can only ever reveal client-facing tooling, never backend
# language or infra, so this is deliberately a short, checkable list rather
# than a guess at everything a company might use.
_TECH_SIGNATURES: tuple[tuple[str, str], ...] = (
    ("Next.js", "_next/static"),
    ("React", "react-dom"),
    ("Vue.js", "vue.runtime"),
    ("WordPress", "wp-content"),
    ("Shopify", "cdn.shopify.com"),
    ("Webflow", "assets.website-files.com"),
    ("Squarespace", "squarespace.com"),
    ("Segment", "cdn.segment.com"),
    ("Intercom", "widget.intercom.io"),
    ("HubSpot", "js.hs-scripts.com"),
    ("Google Tag Manager", "googletagmanager.com"),
    ("Stripe", "js.stripe.com"),
    ("Cloudflare", "cdn.cloudflare.com"),
    ("Amplitude", "cdn.amplitude.com"),
    ("Mixpanel", "cdn.mxpnl.com"),
)


def _detected_technologies(html: str) -> list[str]:
    lowered = html.lower()
    return [label for label, marker in _TECH_SIGNATURES if marker.lower() in lowered]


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


def _logo_url(soup: BeautifulSoup, base_url: str) -> Optional[str]:
    icons: dict[str, str] = {}
    for link in soup.find_all("link", href=True):
        rel = link.get("rel") or []
        rel_text = " ".join(rel) if isinstance(rel, list) else str(rel)
        rel_text = rel_text.lower()
        for candidate in _ICON_RELS:
            if candidate in rel_text:
                icons.setdefault(candidate, link["href"].strip())
                break

    href = next((icons[rel] for rel in _ICON_RELS if rel in icons), None)
    if not href:
        og_image = soup.find("meta", attrs={"property": "og:image"})
        if og_image and og_image.get("content"):
            href = og_image["content"].strip()
    return urljoin(base_url, href) if href else None


def _linkedin_company_url(soup: BeautifulSoup) -> Optional[str]:
    """First linkedin.com/company/... link anywhere on the page, usually a
    footer/nav social link. No search fallback: a company that doesn't link
    its own LinkedIn just doesn't get that source this run."""
    for anchor in soup.find_all("a", href=True):
        match = _LINKEDIN_COMPANY_URL.match(anchor["href"].strip())
        if match:
            return match.group(0)
    return None


def parse_homepage(url: str, response: httpx.Response) -> HomepageResult:
    """Pure-ish parsing step, split out so tests can exercise it directly."""
    html = response.text[: settings.max_homepage_bytes]
    soup = BeautifulSoup(html, "html.parser")

    for junk in soup(["script", "style", "noscript"]):
        junk.decompose()

    title = soup.title.string.strip() if soup.title and soup.title.string else None
    # Deduplicated: a good number of sites repeat the same heading in
    # separate mobile/desktop markup, which otherwise fills the cap with
    # three copies of one heading instead of eight distinct ones.
    headings: list[str] = []
    for h in soup.find_all(["h1", "h2"]):
        text = h.get_text(" ", strip=True)
        if text and text not in headings:
            headings.append(text)
        if len(headings) >= 8:
            break
    body_text = soup.get_text(" ", strip=True)

    return HomepageResult(
        url=url,
        final_url=str(response.url),
        status_code=response.status_code,
        title=title[:300] if title else None,
        description=_meta_description(soup),
        headings=headings,
        word_count=len(body_text.split()),
        body_text=body_text[: settings.max_body_text_chars] or None,
        linkedin_url=_linkedin_company_url(soup),
        logo_url=_logo_url(soup, str(response.url)),
        detected_technologies=_detected_technologies(html),
    )


@retry_on_transient_connection_error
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


# Arabic, Hebrew, Devanagari, CJK, Hangul, Cyrillic - the scripts most likely
# to show up on a company's own-language homepage regardless of the
# Accept-Language header we send (many sites pick a locale by IP geolocation,
# not by request headers). A Latin-script non-English language (French,
# Spanish...) is a known gap: telling those apart from English needs real
# language ID, not a script check, and nothing has asked for that yet.
_NON_LATIN_SCRIPT = re.compile(
    "["
    "֐-ࣿ"  # Hebrew, Arabic, Arabic Supplement/Extended-A
    "ऀ-ॿ"  # Devanagari
    "぀-ヿ"  # Hiragana, Katakana
    "一-鿿"  # CJK Unified Ideographs
    "가-힣"  # Hangul syllables
    "Ѐ-ӿ"  # Cyrillic
    "]"
)


def needs_translation(result: HomepageResult) -> bool:
    """Checked against title/description only - cheap, no LLM call, and the
    common English-site case never reaches translate_homepage_to_english."""
    sample = " ".join(filter(None, [result.title, result.description]))
    return bool(_NON_LATIN_SCRIPT.search(sample))


class _EnglishHomepageText(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    headings: list[str] = Field(default_factory=list)


_TRANSLATION_PROMPT = (
    "Translate the fields below to English. Preserve meaning and tone, do "
    "not summarize, do not add anything not present in the source. Return a "
    "field unchanged if it's already in English.\n\n"
    "Title: {title}\nDescription: {description}\nHeadings:\n{headings}"
)


async def translate_homepage_to_english(
    result: HomepageResult, provider: BaseLLMProvider
) -> HomepageResult:
    """Only title/description/headings change - word_count, body_text (the
    synthesis input, where the model is told to answer in English regardless
    of source language) and every other field pass through untouched."""
    translated = await provider.generate_structured(
        _TRANSLATION_PROMPT.format(
            title=result.title or "(none)",
            description=result.description or "(none)",
            headings="\n".join(result.headings) or "(none)",
        ),
        _EnglishHomepageText,
    )
    return result.model_copy(
        update={
            "title": translated.title or result.title,
            "description": translated.description or result.description,
            "headings": translated.headings or result.headings,
        }
    )
