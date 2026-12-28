"""Three checks of the founder's own website: how fast the home page arrives,
six safety checks, and which pages an AI assistant can read. Every result is
measured on the request; nothing is guessed or written by a model."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from app.pipelines.founder_customers.schemas.reports import CheckedPage, SafetyCheck, SiteCheck
from app.utils.http_client import get_public_web_client

MAX_PAGES = 8
MAX_BYTES = 2_000_000
# A page with fewer words in its HTML shows its text only after scripts run.
MIN_WORDS = 50
AI_AGENTS = ("GPTBot", "ClaudeBot", "PerplexityBot")
TIMEOUT_SECONDS = 8.0
TOTAL_SECONDS = 25.0
_SKIPPED = (".pdf", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".zip", ".mp4", ".xml", ".json")
_ERRORS = (httpx.HTTPError, httpx.InvalidURL, TimeoutError, UnicodeError)


@dataclass(frozen=True)
class _Fetched:
    url: str
    status: int
    headers: httpx.Headers
    text: str
    seconds: float


async def _fetch(client: httpx.AsyncClient, url: str) -> _Fetched:
    started = time.perf_counter()
    async with client.stream("GET", url, timeout=TIMEOUT_SECONDS) as response:
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) >= MAX_BYTES:
                break
        return _Fetched(
            url=str(response.url),
            status=response.status_code,
            headers=response.headers,
            text=bytes(body[:MAX_BYTES]).decode(response.charset_encoding or "utf-8", "replace"),
            seconds=time.perf_counter() - started,
        )


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _links(page: _Fetched) -> list[str]:
    """Other pages of the same site that the home page links to."""
    soup = BeautifulSoup(page.text, "html.parser")
    home = urldefrag(page.url)[0].rstrip("/")
    links: dict[str, None] = {}
    for anchor in soup.find_all("a", href=True):
        try:
            url = urldefrag(urljoin(page.url, anchor["href"].strip()))[0]
            parts = urlsplit(url)
        except ValueError:
            continue
        if parts.scheme not in ("http", "https") or _host(url) != _host(page.url):
            continue
        if parts.path.lower().endswith(_SKIPPED) or url.rstrip("/") == home:
            continue
        links.setdefault(url.rstrip("/"))
        if len(links) == MAX_PAGES - 1:
            break
    return list(links)


def _problem(page: _Fetched, robots: RobotFileParser) -> str | None:
    if page.status != 200:
        return "The page does not open"
    if not all(robots.can_fetch(agent, page.url) for agent in AI_AGENTS):
        return "Your robots.txt file blocks AI assistants"
    soup = BeautifulSoup(page.text, "html.parser")
    meta = soup.find("meta", attrs={"name": "robots"})
    noindex = f"{meta.get('content', '') if meta else ''} {page.headers.get('x-robots-tag', '')}"
    if "noindex" in noindex.lower():
        return "The page asks not to be listed"
    for hidden in soup(["script", "style", "noscript", "template"]):
        hidden.decompose()
    if len(soup.get_text(" ", strip=True).split()) < MIN_WORDS:
        return "The text only shows after scripts run"
    return None


def _safety(home: _Fetched, plain: _Fetched | None) -> list[SafetyCheck]:
    secure = home.url.startswith("https://")
    headers = home.headers
    framing = "x-frame-options" in headers or "frame-ancestors" in headers.get(
        "content-security-policy", ""
    )
    return [
        SafetyCheck(label="Opens with a secure connection (https)", passed=secure),
        SafetyCheck(
            label="Sends plain http visitors to https",
            passed=plain is not None and plain.url.startswith("https://"),
        ),
        SafetyCheck(
            label="Tells browsers to always use https",
            passed=secure and "strict-transport-security" in headers,
        ),
        SafetyCheck(
            label="Stops browsers guessing file types",
            passed=headers.get("x-content-type-options", "").lower().startswith("nosniff"),
        ),
        SafetyCheck(label="Cannot be framed by another site", passed=framing),
        SafetyCheck(label="Limits what it tells other sites", passed="referrer-policy" in headers),
    ]


async def _robots(client: httpx.AsyncClient, home_url: str) -> RobotFileParser:
    """A site with no readable robots.txt blocks nobody."""
    robots = RobotFileParser()
    try:
        found = await _fetch(client, urljoin(home_url, "/robots.txt"))
    except _ERRORS:
        found = None
    robots.parse(found.text.splitlines() if found and found.status == 200 else [])
    return robots


async def _page(client: httpx.AsyncClient, url: str, robots: RobotFileParser) -> CheckedPage:
    try:
        fetched = await _fetch(client, url)
    except _ERRORS:
        return CheckedPage(url=url, readable=False, problem="The page does not open")
    if "html" not in fetched.headers.get("content-type", "html"):
        return CheckedPage(url=url, readable=False, problem="The page is not a web page")
    problem = await asyncio.to_thread(_problem, fetched, robots)
    return CheckedPage(url=url, readable=problem is None, problem=problem)


async def _plain(client: httpx.AsyncClient, home_url: str) -> _Fetched | None:
    parts = urlsplit(home_url)
    try:
        return await _fetch(client, f"http://{parts.netloc}/")
    except _ERRORS:
        return None


async def _run(client: httpx.AsyncClient, website: str) -> SiteCheck:
    home = await _fetch(client, website)
    if home.status >= 400:
        return SiteCheck(status="unreachable", website=website, checked_at=datetime.now(UTC))
    robots, plain = await asyncio.gather(_robots(client, home.url), _plain(client, home.url))
    links = await asyncio.to_thread(_links, home)
    first = await asyncio.to_thread(_problem, home, robots)
    others = await asyncio.gather(*(_page(client, url, robots) for url in links))
    return SiteCheck(
        status="done",
        website=website,
        checked_at=datetime.now(UTC),
        seconds=round(home.seconds, 1),
        safety=_safety(home, plain),
        pages=[CheckedPage(url=home.url, readable=first is None, problem=first), *others],
    )


async def check(website: str, client: httpx.AsyncClient | None = None) -> SiteCheck:
    """The default client refuses private addresses on every hop."""
    try:
        async with asyncio.timeout(TOTAL_SECONDS):
            return await _run(client or get_public_web_client(), website)
    except _ERRORS:
        return SiteCheck(status="unreachable", website=website, checked_at=datetime.now(UTC))
