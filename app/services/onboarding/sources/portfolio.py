"""A person's own site, read a little further than its home page: the profile links
it shows, a few of its own pages for role and employer, and a resume file it links
to. Every part may fail or run out of time on its own; the rest is still returned."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from html.parser import HTMLParser
from typing import TypeVar
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from pydantic import BaseModel

from app.core.llm.base import BaseLLMProvider
from app.schemas.onboarding import DraftResume, FoundRow
from app.schemas.resume import ResumeParseResult
from app.services import resume_parse
from app.services.onboarding.sources import github, personal_site, site_profile
from app.utils.resume_text import DOCX_CONTENT_TYPE, PDF_CONTENT_TYPE

logger = logging.getLogger(__name__)

T = TypeVar("T")

RESUME_SOURCE_NAME = "Your resume"
MAX_RESUME_BYTES = 5 * 1024 * 1024
MAX_EXTRA_PAGES = 3

# Pages, then the parallel parts, then a GitHub profile named only by the resume:
# together they stay inside about 45 seconds.
PAGES_SECONDS = 10.0
PARTS_SECONDS = 26.0
LATE_GITHUB_SECONDS = 8.0

_MAX_ANCHORS = 500
# site_profile keeps this much visible text, so the pages share it.
_MODEL_TEXT = 6000
_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_X_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_SLUG = re.compile(r"^[A-Za-z0-9_.%-]{1,100}$")
_GITHUB_RESERVED = frozenset(
    {
        "about",
        "apps",
        "collections",
        "contact",
        "customer-stories",
        "enterprise",
        "events",
        "explore",
        "features",
        "join",
        "login",
        "logout",
        "marketplace",
        "new",
        "notifications",
        "organizations",
        "orgs",
        "pricing",
        "pulls",
        "issues",
        "search",
        "security",
        "sessions",
        "settings",
        "signup",
        "site",
        "sponsors",
        "team",
        "topics",
        "trending",
    }
)
_X_RESERVED = frozenset(
    {"home", "i", "intent", "share", "search", "hashtag", "explore", "settings", "login", "tos"}
)
_FIRST_PAGES = frozenset({"about", "resume", "cv", "résumé"})
_MORE_PAGES = frozenset({"experience", "work", "projects", "project", "portfolio", "contact"})
_PAGE_EXTENSIONS = frozenset({"", "html", "htm", "php", "aspx"})
_RESUME_WORDS = ("resume", "cv", "curriculum", "résumé")
_GENERIC_TYPES = frozenset(
    {"", "application/octet-stream", "binary/octet-stream", "application/x-download"}
)
_EXTENSION_TYPES = {".pdf": PDF_CONTENT_TYPE, ".docx": DOCX_CONTENT_TYPE}
_MAGIC = {PDF_CONTENT_TYPE: b"%PDF", DOCX_CONTENT_TYPE: b"PK"}


@dataclass(frozen=True)
class Anchor:
    url: str
    text: str


class PortfolioRead(BaseModel):
    """What the site and the files it links to say. `url` is the home page's final
    address, `about` its own description."""

    rows: list[FoundRow]
    name: str | None = None
    about: str | None = None
    url: str | None = None
    resume: DraftResume | None = None


class _Anchors(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []
        self._href: str | None = None
        self._label = ""
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        self._close()
        values = {name.lower(): value or "" for name, value in attrs}
        self._href = values.get("href", "").strip()
        self._label = values.get("aria-label") or values.get("title") or ""
        self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._close()

    def close(self) -> None:
        super().close()
        self._close()

    def _close(self) -> None:
        if self._href:
            text = re.sub(r"\s+", " ", " ".join(self._text)).strip() or self._label.strip()
            self.found.append((self._href, text))
        self._href = None


def anchors(html: str, base_url: str) -> list[Anchor]:
    """Every http or https link on the page, made absolute against the page's own
    address, without fragments, first one kept."""
    parser = _Anchors()
    parser.feed(html)
    parser.close()
    seen: dict[str, Anchor] = {}
    for href, text in parser.found[:_MAX_ANCHORS]:
        absolute = urljoin(base_url, href)
        parts = urlsplit(absolute)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            continue
        cleaned = parts._replace(fragment="").geturl()
        seen.setdefault(cleaned, Anchor(url=cleaned, text=text))
    return list(seen.values())


def _site_host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _base_host(host: str) -> str:
    for prefix in ("www.", "m.", "mobile."):
        host = host.removeprefix(prefix)
    return host


def profile_link(url: str) -> tuple[str, str] | None:
    """The row key and the clean profile address a link stands for, or None when it
    is not a person's profile."""
    parts = urlsplit(url if urlsplit(url).scheme else f"https://{url.strip()}")
    if parts.scheme not in {"http", "https"}:
        return None
    host = _base_host((parts.hostname or "").lower())
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if not segments:
        return None
    first = segments[0]

    if host == "github.com":
        if _LOGIN.match(first) and first.lower() not in _GITHUB_RESERVED:
            return "github", f"https://github.com/{first}"
        return None
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        if first.lower() == "in" and len(segments) > 1 and _SLUG.match(segments[1]):
            return "linkedin", f"https://www.linkedin.com/in/{segments[1]}"
        return None
    if host in {"x.com", "twitter.com"}:
        handle = first.removeprefix("@")
        if _X_HANDLE.match(handle) and handle.lower() not in _X_RESERVED:
            return "x", f"https://x.com/{handle}"
        return None
    if host == "youtube.com":
        if first.startswith("@") and _SLUG.match(first[1:]):
            return "youtube", f"https://www.youtube.com/{first}"
        if first in {"channel", "c", "user"} and len(segments) > 1 and _SLUG.match(segments[1]):
            return "youtube", f"https://www.youtube.com/{first}/{segments[1]}"
        return None
    if host in {"threads.net", "threads.com"}:
        if first.startswith("@") and _SLUG.match(first[1:]):
            return "threads", f"https://www.{host}/{first}"
        return None
    return None


def _words(value: str) -> set[str]:
    return set(re.findall(r"\w+", value.lower()))


def _extension(path: str) -> str:
    last = path.rstrip("/").rsplit("/", 1)[-1]
    return last.rsplit(".", 1)[-1].lower() if "." in last else ""


def pick_pages(found: list[Anchor], home_url: str) -> list[str]:
    """Up to three more HTML pages of the same site that likely say who the person
    is, about and resume pages first."""
    host = _site_host(home_url)
    home_path = urlsplit(home_url).path.rstrip("/")
    first: list[str] = []
    more: list[str] = []
    seen: set[str] = set()
    for anchor in found:
        parts = urlsplit(anchor.url)
        if _site_host(anchor.url) != host or _extension(parts.path) not in _PAGE_EXTENSIONS:
            continue
        key = parts._replace(query="").geturl().rstrip("/")
        if parts.path.rstrip("/") == home_path or key in seen:
            continue
        words = _words(unquote(parts.path)) | _words(anchor.text)
        if words & _FIRST_PAGES:
            first.append(anchor.url)
        elif words & _MORE_PAGES:
            more.append(anchor.url)
        else:
            continue
        seen.add(key)
    return (first + more)[:MAX_EXTRA_PAGES]


def pick_resume(found: list[Anchor]) -> str | None:
    """The first linked PDF or DOCX that names itself a resume or CV."""
    for anchor in found:
        if personal_site.is_social(anchor.url):
            continue
        path = unquote(urlsplit(anchor.url).path).lower()
        if not path.endswith((".pdf", ".docx")):
            continue
        said = f"{path} {anchor.text.lower()}"
        if any(word in said for word in _RESUME_WORDS):
            return anchor.url
    return None


def _row(key: str, value: str, source_name: str, url: str, now: datetime) -> FoundRow:
    return FoundRow(
        key=key,
        value=value,
        source="public",
        source_name=source_name,
        source_url=url,
        read_at=now,
    )


def link_rows(pages: list[tuple[str, str]], found: list[list[Anchor]]) -> list[FoundRow]:
    """One row per profile kind, from the first page that links to it."""
    now = datetime.now(UTC)
    rows: dict[str, FoundRow] = {}
    for (_, page_url), page_anchors in zip(pages, found, strict=True):
        for anchor in page_anchors:
            kind = profile_link(anchor.url)
            if kind and kind[0] not in rows:
                rows[kind[0]] = _row(kind[0], kind[1], personal_site.SOURCE_NAME, page_url, now)
    return list(rows.values())


def _media_type(content_type: str, url: str) -> str | None:
    media = content_type.split(";")[0].strip().lower()
    if media in _MAGIC:
        return media
    if media in _GENERIC_TYPES:
        path = urlsplit(url).path.lower()
        return next((t for ext, t in _EXTENSION_TYPES.items() if path.endswith(ext)), None)
    return None


async def download_resume(http: httpx.AsyncClient, url: str) -> tuple[bytes, str] | None:
    """The file's bytes and type, held in memory only. A file past the cap is
    dropped as soon as it passes it; anything not a PDF or DOCX is ignored."""
    if personal_site.is_social(url):
        return None
    async with http.stream("GET", url) as response:
        if response.status_code != 200 or personal_site.is_social(str(response.url)):
            return None
        media = _media_type(response.headers.get("content-type", ""), str(response.url))
        if media is None:
            return None
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_RESUME_BYTES:
            return None
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > MAX_RESUME_BYTES:
                return None
            chunks.append(chunk)
    data = b"".join(chunks)
    return (data, media) if data.startswith(_MAGIC[media]) else None


async def _parse_resume(
    http: httpx.AsyncClient, url: str, provider: BaseLLMProvider
) -> ResumeParseResult | None:
    file = await download_resume(http, url)
    if file is None:
        return None
    data, media = file
    return await resume_parse.parse_resume(data=data, content_type=media, provider=provider)


def draft_resume(result: ResumeParseResult) -> DraftResume | None:
    skills = [s.strip() for s in result.skills if s and s.strip()]
    resume = DraftResume(
        skills=skills[:100],
        work_history=result.work_history[:30],
        education=result.education[:10],
        projects=result.projects[:20],
        certificates=result.certificates[:30],
        languages=result.languages[:20],
    )
    return None if resume.is_empty() else resume


def resume_rows(result: ResumeParseResult, file_url: str) -> list[FoundRow]:
    now = datetime.now(UTC)
    rows: list[FoundRow] = []
    for key, value in (("linkedin", result.linkedin_url), ("github", result.github_url)):
        kind = profile_link(value) if value and value.strip() else None
        if kind and kind[0] == key:
            rows.append(_row(key, kind[1], RESUME_SOURCE_NAME, file_url, now))
    site = (result.portfolio_url or "").strip()
    if site:
        site = site if urlsplit(site).scheme else f"https://{site}"
        if urlsplit(site).scheme in {"http", "https"} and not personal_site.is_social(site):
            rows.append(_row("website", site, RESUME_SOURCE_NAME, file_url, now))
    if result.location and result.location.strip():
        rows.append(_row("location", result.location.strip(), RESUME_SOURCE_NAME, file_url, now))
    return rows


def _combined(pages: list[tuple[str, str]]) -> tuple[str, str]:
    """All pages as one, each given an equal share of the text the model reads, so
    an about page is not crowded out by a long home page."""
    share = max(_MODEL_TEXT // len(pages), 200)
    parts = [escape(site_profile.visible_text(html)[:share]) for html, _ in pages]
    return "".join(f"<p>{part}</p>" for part in parts), pages[0][1]


async def _part(work: Callable[[], Awaitable[T]], seconds: float, label: str, empty: T) -> T:
    try:
        async with asyncio.timeout(seconds):
            return await work()
    except TimeoutError:
        logger.info("onboarding portfolio: %s ran out of time", label)
    except Exception as exc:  # noqa: BLE001 - one part failing must not lose the others
        logger.info("onboarding portfolio: %s failed (%s)", label, type(exc).__name__)
    return empty


async def _fetch_pages(
    http: httpx.AsyncClient, url: str, pages: list[tuple[str, str]], seconds: float
) -> None:
    """Fills `pages` as they arrive, so a timeout keeps the home page."""
    try:
        async with asyncio.timeout(seconds):
            home = await personal_site.fetch(http, url)
            if home is None:
                return
            pages.append(home)
            targets = pick_pages(anchors(*home), home[1])
            more = await asyncio.gather(
                *(personal_site.fetch(http, target) for target in targets),
                return_exceptions=True,
            )
    except TimeoutError:
        logger.info("onboarding portfolio: pages ran out of time")
        return
    host = _site_host(pages[0][1])
    for page in more:
        if isinstance(page, BaseException):
            logger.info("onboarding portfolio: a page failed (%s)", type(page).__name__)
        elif page is not None and _site_host(page[1]) == host:
            pages.append(page)


def _login(rows: list[FoundRow]) -> str | None:
    url = next((row.value for row in rows if row.key == "github"), None)
    return url.rsplit("/", 1)[-1] if url else None


async def read(
    url: str,
    *,
    web_http: httpx.AsyncClient,
    github_http: httpx.AsyncClient | None = None,
    site_provider: BaseLLMProvider | None = None,
    resume_provider: BaseLLMProvider | None = None,
    pages_seconds: float = PAGES_SECONDS,
    parts_seconds: float = PARTS_SECONDS,
) -> PortfolioRead:
    """Without `github_http` no GitHub profile is read; without `resume_provider` no
    resume is downloaded; without `site_provider` no model reads the pages."""
    pages: list[tuple[str, str]] = []
    await _fetch_pages(web_http, url, pages, pages_seconds)
    if not pages:
        return PortfolioRead(rows=[])

    home_html, home_url = pages[0]
    found = [anchors(html, page_url) for html, page_url in pages]
    links = link_rows(pages, found)
    resume_url = (
        pick_resume([a for page_anchors in found for a in page_anchors])
        if resume_provider
        else None
    )
    page_login = _login(links)

    async def no_rows() -> list[FoundRow]:
        return []

    async def no_resume() -> ResumeParseResult | None:
        return None

    site_work = (
        (lambda: site_profile.read(site_provider, _combined(pages))) if site_provider else no_rows
    )
    github_work = (
        (lambda: github.read_login(github_http, page_login))
        if github_http is not None and page_login
        else no_rows
    )
    resume_work = (
        (lambda: _parse_resume(web_http, resume_url, resume_provider))
        if resume_url and resume_provider
        else no_resume
    )
    site_rows, github_rows, parsed = await asyncio.gather(
        _part(site_work, parts_seconds, "site profile", []),
        _part(github_work, parts_seconds, "github profile", []),
        _part(resume_work, parts_seconds, "resume", None),
    )

    from_resume = resume_rows(parsed, resume_url) if parsed and resume_url else []
    if github_http is not None and not github_rows and not page_login:
        resume_login = _login(from_resume)
        if resume_login:
            github_rows = await _part(
                lambda: github.read_login(github_http, resume_login),
                LATE_GITHUB_SECONDS,
                "github profile",
                [],
            )

    # lookup imports this module, so its normaliser is imported here.
    from app.services.onboarding.lookup import normalise

    # The portfolio is their website, and what they wrote themselves outranks GitHub.
    own_site = _row("website", home_url, personal_site.SOURCE_NAME, home_url, datetime.now(UTC))
    everything = normalise([own_site, *links, *site_rows, *from_resume, *github_rows])
    name = (
        parsed.full_name.strip()
        if parsed and parsed.full_name and parsed.full_name.strip()
        else None
    )
    if name is None:
        name = next((row.value for row in everything if row.key == "name"), None)
    return PortfolioRead(
        rows=[row for row in everything if row.key not in {"name", "about"}],
        name=name,
        about=personal_site.description_of(home_html),
        url=home_url,
        resume=draft_resume(parsed) if parsed else None,
    )
