"""What to fix on the founder's own website, measured from the pages that were
fetched. Each finding says whether it passed, what was seen, and what to do.
Rules only, nothing written by a model. Pure."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from app.pipelines.founder_customers.schemas.facts import CompanyFacts
from app.pipelines.founder_customers.schemas.reports import (
    CheckedPage,
    SafetyCheck,
    SiteFinding,
    SiteLookup,
)
from app.pipelines.founder_customers.services.page_fetch import Fetched

# A search result shows about this much before it cuts the line.
TITLE_MAX = 60
TITLE_MIN = 15
DESCRIPTION_MIN = 50
DESCRIPTION_MAX = 160
FAST_SECONDS = 1.0
HEAVY_KB = 500

_ACTIONS = re.compile(
    r"\b(sign ?up|get started|start (free|now|for free)|try|book|demo|buy|order|subscribe|"
    r"get a quote|request|join|contact sales|create (an )?account|shop now|download)\b",
    re.IGNORECASE,
)
_CONTACT = re.compile(r"\b(contact|talk to us|get in touch|support|help)\b", re.IGNORECASE)
_PRIVACY = re.compile(r"\bprivacy\b", re.IGNORECASE)


@dataclass(frozen=True)
class Extras:
    """Files beside the pages that search engines and assistants look for."""

    sitemap: bool
    llms: bool


@dataclass(frozen=True)
class HomePage:
    page: Fetched
    soup: BeautifulSoup
    facts: CompanyFacts


def _meta(soup: BeautifulSoup, name: str) -> str:
    tag = soup.find("meta", attrs={"name": name}) or soup.find("meta", attrs={"property": name})
    return " ".join(str(tag.get("content") or "").split()) if tag else ""


def _links(soup: BeautifulSoup) -> list[tuple[str, str]]:
    return [
        (str(tag.get("href") or ""), tag.get_text(" ", strip=True)[:120])
        for tag in soup.find_all(["a", "button"])
    ]


def _length(text: str, low: int, high: int, what: str) -> tuple[bool, str]:
    if not text:
        return False, f"No {what} was found."
    size = len(text)
    if size < low:
        return False, f"Only {size} characters, so it says little."
    if size > high:
        return False, f"{size} characters, so it is cut in the results."
    return True, f"{size} characters, the right length."


def lookup(home: HomePage) -> SiteLookup:
    """How the site looks in a search result and when somebody shares it."""
    soup = home.soup
    title = " ".join(soup.title.get_text(" ").split()) if soup.title else ""
    image = _meta(soup, "og:image")
    return SiteLookup(
        title=title[:300] or None,
        description=(_meta(soup, "description") or _meta(soup, "og:description"))[:500] or None,
        share_image=image if image.startswith("https://") and len(image) <= 1000 else None,
        built_with=_meta(soup, "generator")[:80] or None,
        language=str(soup.html.get("lang") or "")[:20] or None if soup.html else None,
        words=len(home.soup.get_text(" ", strip=True).split()),
        weight_kb=round(home.page.size / 1024),
        facts=home.facts,
    )


def _found(home: HomePage, pages: Sequence[CheckedPage], extras: Extras) -> list[SiteFinding]:
    soup, look = home.soup, lookup(home)
    title_ok, title_seen = _length(look.title or "", TITLE_MIN, TITLE_MAX, "page title")
    about_ok, about_seen = _length(
        _meta(soup, "description"), DESCRIPTION_MIN, DESCRIPTION_MAX, "description"
    )
    headings = len(soup.find_all("h1"))
    hidden = [page.url for page in pages if not page.readable]
    return [
        SiteFinding(
            id="title",
            area="found",
            impact="high",
            label="A page title that fits in Google",
            passed=title_ok,
            seen=title_seen,
            fix="Write one line of 15 to 60 characters: your name, then what you do.",
        ),
        SiteFinding(
            id="description",
            area="found",
            impact="high",
            label="A description under the title",
            passed=about_ok,
            seen=about_seen,
            fix="Add a description of 50 to 160 characters that says who it is for.",
        ),
        SiteFinding(
            id="ai_pages",
            area="found",
            impact="high",
            label="AI assistants can read every page we opened",
            passed=not hidden,
            seen=f"{len(pages) - len(hidden)} of {len(pages)} pages can be read.",
            fix="Put the text in the page itself, and let assistants in through robots.txt.",
            pages=hidden,
        ),
        SiteFinding(
            id="heading",
            area="found",
            impact="medium",
            label="One main heading",
            passed=headings == 1,
            seen="No main heading was found."
            if not headings
            else f"{headings} main {'heading' if headings == 1 else 'headings'} on the home page.",
            fix="Use one H1 on the home page that says what you do.",
        ),
        SiteFinding(
            id="sitemap",
            area="found",
            impact="medium",
            label="A sitemap for search engines",
            passed=extras.sitemap,
            seen="sitemap.xml opens." if extras.sitemap else "No sitemap.xml was found.",
            fix="Publish /sitemap.xml so new pages are found sooner.",
        ),
        SiteFinding(
            id="structured",
            area="found",
            impact="medium",
            label="Company details search engines can read",
            passed=soup.find("script", attrs={"type": "application/ld+json"}) is not None,
            seen="Structured data was looked for on the home page.",
            fix="Add schema.org Organization data with your name, logo and social pages.",
        ),
        SiteFinding(
            id="llms",
            area="found",
            impact="low",
            label="A short guide for AI assistants",
            passed=extras.llms,
            seen="llms.txt opens." if extras.llms else "No llms.txt was found.",
            fix="Publish /llms.txt with a few lines on what you do and your main pages.",
        ),
    ]


def _speed(home: HomePage) -> list[SiteFinding]:
    page, weight = home.page, round(home.page.size / 1024)
    packed = page.headers.get("content-encoding", "") in ("gzip", "br", "zstd", "deflate")
    return [
        SiteFinding(
            id="fast",
            area="speed",
            impact="high",
            label="The home page arrives in under a second",
            passed=page.seconds < FAST_SECONDS,
            seen=f"It took {page.seconds:.1f} seconds from our server.",
            fix="Serve the page from a cache or a CDN close to your buyers.",
        ),
        SiteFinding(
            id="weight",
            area="speed",
            impact="medium",
            label="A light page",
            passed=weight <= HEAVY_KB,
            seen=f"The page itself is {weight} KB, before pictures.",
            fix="Move large scripts and data out of the page itself.",
        ),
        SiteFinding(
            id="packed",
            area="speed",
            impact="medium",
            label="Sent compressed",
            passed=packed,
            seen="The page is compressed." if packed else "The page is sent uncompressed.",
            fix="Turn on gzip or Brotli on your server.",
        ),
    ]


def _buying(home: HomePage) -> list[SiteFinding]:
    soup, links = home.soup, _links(home.soup)
    action = next((text for _, text in links if _ACTIONS.search(text)), None)
    contact = any(
        href.startswith(("mailto:", "tel:")) or _CONTACT.search(f"{text} {urlsplit(href).path}")
        for href, text in ((_safe(href), text) for href, text in links)
    )
    phone = bool(_meta(soup, "viewport"))
    share = lookup(home).share_image is not None
    social = len(home.facts.links)
    return [
        SiteFinding(
            id="action",
            area="buy",
            impact="high",
            label="A clear next step",
            passed=action is not None,
            seen=f'We found "{action[:40]}".' if action else "No sign up, demo or buy button.",
            fix="Put one button near the top: try it, book a call or buy.",
        ),
        SiteFinding(
            id="contact",
            area="buy",
            impact="high",
            label="A way to reach you",
            passed=contact,
            seen="A contact link was found." if contact else "No contact link on the home page.",
            fix="Link a contact page or an email address from the home page.",
        ),
        SiteFinding(
            id="phone",
            area="buy",
            impact="high",
            label="Fits a phone",
            passed=phone,
            seen="The page sets its width for phones."
            if phone
            else "The page never sets its width for phones.",
            fix="Add a viewport tag and check the page on a phone.",
        ),
        SiteFinding(
            id="share",
            area="buy",
            impact="medium",
            label="A picture when somebody shares your link",
            passed=share,
            seen="A share picture is set." if share else "No share picture is set.",
            fix="Set an og:image of 1200 by 630 pixels.",
        ),
        SiteFinding(
            id="social",
            area="buy",
            impact="low",
            label="Links to your social pages",
            passed=social > 0,
            seen=f"{social} found." if social else "None were found on the home page.",
            fix="Link your LinkedIn or X page, so buyers can check who you are.",
        ),
        SiteFinding(
            id="privacy",
            area="buy",
            impact="medium",
            label="A privacy page",
            passed=any(_PRIVACY.search(f"{href} {text}") for href, text in links),
            seen="We looked for the link on the home page.",
            fix="Link a privacy page. Many companies ask for one before they buy.",
        ),
    ]


def _safe(href: str) -> str:
    try:
        urlsplit(href)
    except ValueError:
        return ""
    return href


_SAFETY_FIX = {
    "Opens with a secure connection (https)": ("high", "Turn on https for the whole site."),
    "Sends plain http visitors to https": ("high", "Redirect every http address to https."),
    "Tells browsers to always use https": ("medium", "Send the Strict-Transport-Security header."),
    "Stops browsers guessing file types": ("low", "Send X-Content-Type-Options: nosniff."),
    "Cannot be framed by another site": ("low", "Send X-Frame-Options: SAMEORIGIN."),
    "Limits what it tells other sites": ("low", "Send a Referrer-Policy header."),
}


def _safety(checks: Sequence[SafetyCheck]) -> list[SiteFinding]:
    findings = []
    for index, check in enumerate(checks):
        impact, fix = _SAFETY_FIX.get(check.label, ("low", ""))
        findings.append(
            SiteFinding(
                id=f"safe_{index}",
                area="safe",
                impact=impact,  # type: ignore[arg-type]
                label=check.label,
                passed=check.passed,
                seen="Yes." if check.passed else "Not yet.",
                fix=fix,
            )
        )
    return findings


def findings(
    home: HomePage,
    pages: Sequence[CheckedPage],
    safety: Sequence[SafetyCheck],
    extras: Extras,
) -> list[SiteFinding]:
    return [*_buying(home), *_found(home, pages, extras), *_speed(home), *_safety(safety)]
