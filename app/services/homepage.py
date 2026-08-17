"""Tool 1: fetch and summarise the company homepage."""

from __future__ import annotations

import re
from typing import Optional

import httpx
from bs4 import BeautifulSoup

from app.core.config import settings
from app.schemas.dossier import HomepageResult
from app.utils.domain import homepage_url
from app.utils.http_client import get_client

_LINKEDIN_COMPANY_URL = re.compile(
    r"https?://(?:[\w-]+\.)?linkedin\.com/company/[\w-]+/?", re.IGNORECASE
)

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
        detected_technologies=_detected_technologies(html),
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
