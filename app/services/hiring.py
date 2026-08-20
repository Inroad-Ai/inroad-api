"""Tool 3: is this company hiring?

Orchestration only. Each platform lives in `sources/`; this module runs them
concurrently, picks which answer to keep, and adds the presence signals that
come from Olostep searches rather than from a board.

The domain-guessed slug ('maze.co' -> 'maze') is often just wrong - an org's
real ATS slug is picked independently of its domain ('maze.co' is on Ashby as
'mazedesign'). Whatever careers page we find is scanned for an actual ATS
link the company itself published, which - when found - is tried instead of
trusting the guess.
"""

from __future__ import annotations

import asyncio
from typing import Optional

import httpx

from app.schemas.dossier import HiringResult
from app.services.olostep_client import search
from app.services.sources.base import SourceContext
from app.services.sources.careers_page import enrich_careers_page_roles  # noqa: F401
from app.services.sources.registry import ATS_SOURCES, CAREERS_PAGE, ats_source_by_name
from app.utils.domain import company_name, company_slug
from app.utils.http_client import get_client

_OLOSTEP_HIRING_PLATFORMS = (
    # (source name, host filter on the returned URL, search query template)
    ("indeed", "indeed.com", "{name} jobs site:indeed.com"),
    ("linkedin-jobs", "linkedin.com/jobs", "{name} jobs site:linkedin.com/jobs"),
)


async def _probe_olostep_platform(
    host_filter: str, query: str, client: httpx.AsyncClient
) -> Optional[str]:
    """Presence signal only: a matching result on the platform's own domain.
    Same "found something, didn't verify deeply" rigor as the careers-page
    keyword check - scraping and parsing role titles per platform is a second
    problem, not this one."""
    urls = await search(query, client)
    return next((url for url in urls if host_filter in url), None)


async def check_hiring(
    domain: str, client: Optional[httpx.AsyncClient] = None
) -> HiringResult:
    client = client or get_client()
    ctx = SourceContext(
        domain=domain,
        slug=company_slug(domain),
        company_name=company_name(domain),
        client=client,
    )

    # return_exceptions so one dead probe can't cancel the others, and so a
    # failed Olostep search just drops that platform rather than the call.
    results = await asyncio.gather(
        *(source.fetch(ctx) for source in ATS_SOURCES),
        CAREERS_PAGE.scan(ctx),
        *(
            _probe_olostep_platform(host_filter, query.format(name=ctx.company_name), client)
            for _, host_filter, query in _OLOSTEP_HIRING_PLATFORMS
        ),
        return_exceptions=True,
    )
    ats_results = results[: len(ATS_SOURCES)]
    careers_scan = results[len(ATS_SOURCES)]
    platform_results = results[len(ATS_SOURCES) + 1 :]

    careers_result: Optional[HiringResult] = None
    discovered_ats: Optional[tuple[str, str]] = None
    if isinstance(careers_scan, tuple):
        careers_result, discovered_ats = careers_scan

    primary = next(
        (r for r in (*ats_results, careers_result) if isinstance(r, HiringResult)),
        None,
    )

    # A link the company itself published beats every domain-slug guess -
    # worth one more request whenever it names a platform the guesses above
    # didn't already confirm (e.g. maze.co's Greenhouse/Lever/Ashby guesses
    # all miss under slug "maze", but the page links jobs.ashbyhq.com/mazedesign).
    if discovered_ats is not None and (primary is None or primary.source != discovered_ats[0]):
        platform, real_slug = discovered_ats
        source = ats_source_by_name(platform)
        if source is not None:
            discovered_ctx = SourceContext(
                domain=domain,
                slug=real_slug,
                company_name=ctx.company_name,
                client=client,
                slug_is_discovered=True,
            )
            try:
                discovered_result = await source.fetch(discovered_ctx)
            except httpx.HTTPError:
                discovered_result = None
            if discovered_result is not None:
                primary = discovered_result

    additional_sources = [
        source
        for (source, _, _), result in zip(_OLOSTEP_HIRING_PLATFORMS, platform_results)
        if isinstance(result, str)
    ]

    # Fields are resolved one at a time rather than by taking every field
    # from whichever source won. A careers page found on the company's own
    # domain is the only apply target we have actually fetched, so it is kept
    # even when an ATS board supplies the roles - previously the whole
    # careers-page result was dropped the moment any ATS answered.
    company_careers_url = careers_result.careers_url if careers_result else None

    merged = {
        "additional_sources": additional_sources,
        "company_careers_url": company_careers_url,
    }

    if primary is not None:
        return primary.model_copy(update=merged)
    # careers_result is one of the primary candidates, so reaching here means
    # no source answered at all and company_careers_url is necessarily None.
    if additional_sources:
        return HiringResult(is_hiring=True, additional_sources=additional_sources)
    return HiringResult(is_hiring=False, open_roles=None, source=None)
