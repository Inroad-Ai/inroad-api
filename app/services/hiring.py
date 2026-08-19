"""Tool 3: is this company hiring? Greenhouse, Lever and Ashby expose public
JSON keyed by a company slug; failing all three, look for a careers page on
the domain. Indeed, Glassdoor and LinkedIn Jobs are checked too, via Olostep,
but only as a presence signal - role titles keep coming from the ATS APIs,
which hand them back as clean structured JSON, or from
`enrich_careers_page_roles` below, for the careers-page source.

The domain-guessed slug ('maze.co' -> 'maze') is often just wrong - an
org's real ATS slug is picked independently of its domain ('maze.co' is on
Ashby as 'mazedesign'). Whatever careers page we find is scanned for an
actual ATS link the company itself published, which - when found - is
tried instead of trusting the guess."""

from __future__ import annotations

import asyncio
import re
from typing import Optional

import httpx
from pydantic import BaseModel, Field

from app.core.config import CAREERS_PATHS, HIRING_KEYWORDS, settings
from app.core.llm.base import BaseLLMProvider
from app.schemas.dossier import HiringResult, RolePosting
from app.services.olostep_client import scrape, search
from app.utils.domain import company_name, company_slug
from app.utils.http_client import get_client


async def _probe_greenhouse(
    slug: str, client: httpx.AsyncClient
) -> Optional[HiringResult]:
    response = await client.get(settings.greenhouse_api.format(slug=slug))
    if response.status_code != 200:
        return None
    jobs = response.json().get("jobs") or []
    if not jobs:
        return None
    return HiringResult(
        is_hiring=True,
        open_roles=len(jobs),
        source="greenhouse",
        careers_url=f"https://boards.greenhouse.io/{slug}",
        sample_roles=[j.get("title", "") for j in jobs[:5] if j.get("title")],
        role_postings=[
            RolePosting(title=j["title"], url=j.get("absolute_url"))
            for j in jobs[:5]
            if j.get("title")
        ],
    )


async def _probe_lever(slug: str, client: httpx.AsyncClient) -> Optional[HiringResult]:
    response = await client.get(settings.lever_api.format(slug=slug))
    if response.status_code != 200:
        return None
    postings = response.json()
    if not isinstance(postings, list) or not postings:
        return None
    return HiringResult(
        is_hiring=True,
        open_roles=len(postings),
        source="lever",
        careers_url=f"https://jobs.lever.co/{slug}",
        sample_roles=[p.get("text", "") for p in postings[:5] if p.get("text")],
        role_postings=[
            RolePosting(title=p["text"], url=p.get("hostedUrl"))
            for p in postings[:5]
            if p.get("text")
        ],
    )


async def _probe_ashby(slug: str, client: httpx.AsyncClient) -> Optional[HiringResult]:
    response = await client.get(settings.ashby_api.format(slug=slug))
    if response.status_code != 200:
        return None
    jobs = response.json().get("jobs") or []
    if not jobs:
        return None
    return HiringResult(
        is_hiring=True,
        open_roles=len(jobs),
        source="ashby",
        careers_url=f"https://jobs.ashbyhq.com/{slug}",
        sample_roles=[j.get("title", "") for j in jobs[:5] if j.get("title")],
        role_postings=[
            RolePosting(title=j["title"], url=j.get("jobUrl"))
            for j in jobs[:5]
            if j.get("title")
        ],
    )


_ATS_PROBES = {"greenhouse": _probe_greenhouse, "lever": _probe_lever, "ashby": _probe_ashby}

# A careers page commonly links straight to the ATS it actually uses, under
# the org's real platform slug - not a guess, ground truth published by the
# company itself.
_ATS_LINK_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("greenhouse", re.compile(r"(?:boards|job-boards)\.greenhouse\.io/([\w-]+)", re.IGNORECASE)),
    ("lever", re.compile(r"jobs\.lever\.co/([\w-]+)", re.IGNORECASE)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w-]+)", re.IGNORECASE)),
)


def _discover_ats_link(html: str) -> Optional[tuple[str, str]]:
    for platform, pattern in _ATS_LINK_PATTERNS:
        match = pattern.search(html)
        if match:
            return platform, match.group(1)
    return None


async def _scan_careers_pages(
    domain: str, client: httpx.AsyncClient
) -> tuple[Optional[HiringResult], Optional[tuple[str, str]]]:
    """(keyword-hit result, discovered ATS link), from the first careers path
    that yields either. Same "found a page, didn't verify deeply" rigor as
    before for the keyword hit; the ATS link, when present, is what lets the
    caller replace a domain-guessed slug with the real one."""
    for path in CAREERS_PATHS:
        try:
            response = await client.get(f"https://{domain}{path}")
        except httpx.HTTPError:
            continue
        if response.status_code != 200:
            continue
        body = response.text[: settings.max_homepage_bytes]
        ats_link = _discover_ats_link(body)
        careers_result = None
        if any(keyword in body.lower() for keyword in HIRING_KEYWORDS):
            careers_result = HiringResult(
                is_hiring=True,
                # Deliberately None, not 0: we found a page, we did not count roles.
                open_roles=None,
                source="careers-page",
                careers_url=str(response.url),
            )
        if careers_result or ats_link:
            return careers_result, ats_link
    return None, None


# Deliberately generous: a company genuinely running 40 open roles should
# show more than a company running 3, capped only so the dossier and the
# synthesis prompt don't balloon on a large org.
_MAX_EXTRACTED_ROLES = 15
_MAX_PAGE_CHARS_FOR_EXTRACTION = 6000

_ROLE_EXTRACTION_PROMPT = (
    "The text below is a company's careers page. List the job/role titles "
    "that literally appear in it as open positions. Do not invent, infer, "
    "or generalize a title that isn't there. Skip navigation links, "
    "department names, office locations, and anything that is not itself a "
    "role title. If the page is not in English, translate each extracted "
    "title to English rather than leaving it untranslated - the platform "
    "displays these directly. Return an empty list if no roles are "
    "listed.\n\n{page}"
)


class _RoleTitles(BaseModel):
    titles: list[str] = Field(default_factory=list)


def _dedup_titles(titles: list[str]) -> list[str]:
    """Case-insensitive, order-preserving: a listing widget commonly repeats
    a title across a summary card and its detail link."""
    seen: set[str] = set()
    deduped: list[str] = []
    for raw in titles:
        title = raw.strip()
        key = title.lower()
        if title and key not in seen:
            seen.add(key)
            deduped.append(title)
    return deduped


async def enrich_careers_page_roles(
    result: HiringResult, provider: BaseLLMProvider
) -> HiringResult:
    """The careers-page source only confirms a keyword hit - the plain-HTTP
    probe that found it can't see a JS-rendered listing widget, which is what
    most careers pages actually are. Scrape the page through Olostep
    (rendered) and have the model pull out the titles actually listed.
    Caller decides when this is worth running; this always attempts it given
    a URL."""
    assert result.careers_url is not None
    markdown = await scrape(result.careers_url)
    extraction = await provider.generate_structured(
        _ROLE_EXTRACTION_PROMPT.format(page=markdown[:_MAX_PAGE_CHARS_FOR_EXTRACTION]),
        _RoleTitles,
    )
    titles = _dedup_titles(extraction.titles)
    if not titles:
        return result
    capped = titles[:_MAX_EXTRACTED_ROLES]
    return result.model_copy(
        update={
            "sample_roles": capped,
            "open_roles": len(titles),
            "role_postings": [RolePosting(title=title) for title in capped],
        }
    )


_OLOSTEP_HIRING_PLATFORMS = (
    # (source name, host filter on the returned URL, search query template)
    ("indeed", "indeed.com", "{name} jobs site:indeed.com"),
    ("glassdoor", "glassdoor.com", "{name} reviews site:glassdoor.com"),
    ("linkedin-jobs", "linkedin.com/jobs", "{name} jobs site:linkedin.com/jobs"),
)


async def _probe_olostep_platform(
    host_filter: str, query: str, client: httpx.AsyncClient
) -> Optional[str]:
    """Presence signal only: a matching result on the platform's own domain.
    Same "found something, didn't verify deeply" rigor as the careers-page
    keyword check above - scraping and parsing role titles per platform is a
    second problem, not this one."""
    urls = await search(query, client)
    return next((url for url in urls if host_filter in url), None)


async def check_hiring(
    domain: str, client: Optional[httpx.AsyncClient] = None
) -> HiringResult:
    client = client or get_client()
    slug = company_slug(domain)
    name = company_name(domain)

    # return_exceptions so one dead probe can't cancel the others, and so a
    # failed Olostep search just drops that platform rather than the call.
    results = await asyncio.gather(
        _probe_greenhouse(slug, client),
        _probe_lever(slug, client),
        _probe_ashby(slug, client),
        _scan_careers_pages(domain, client),
        *(
            _probe_olostep_platform(host_filter, query.format(name=name), client)
            for _, host_filter, query in _OLOSTEP_HIRING_PLATFORMS
        ),
        return_exceptions=True,
    )
    greenhouse_result, lever_result, ashby_result, careers_scan, *platform_results = results

    careers_result: Optional[HiringResult] = None
    discovered_ats: Optional[tuple[str, str]] = None
    if isinstance(careers_scan, tuple):
        careers_result, discovered_ats = careers_scan

    primary = next(
        (
            r
            for r in (greenhouse_result, lever_result, ashby_result, careers_result)
            if isinstance(r, HiringResult)
        ),
        None,
    )

    # A link the company itself published beats every domain-slug guess -
    # worth one more request whenever it names a platform the guesses above
    # didn't already confirm (e.g. maze.co's Greenhouse/Lever/Ashby guesses
    # all miss under slug "maze", but the page links jobs.ashbyhq.com/mazedesign).
    if discovered_ats is not None and (primary is None or primary.source != discovered_ats[0]):
        platform, real_slug = discovered_ats
        prober = _ATS_PROBES.get(platform)
        if prober is not None:
            try:
                discovered_result = await prober(real_slug, client)
            except httpx.HTTPError:
                discovered_result = None
            if discovered_result is not None:
                primary = discovered_result

    additional_sources = [
        source
        for (source, _, _), result in zip(_OLOSTEP_HIRING_PLATFORMS, platform_results)
        if isinstance(result, str)
    ]

    if primary is not None:
        return primary.model_copy(update={"additional_sources": additional_sources})
    if additional_sources:
        return HiringResult(is_hiring=True, additional_sources=additional_sources)
    return HiringResult(is_hiring=False, open_roles=None, source=None)
