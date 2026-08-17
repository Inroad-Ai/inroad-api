"""Tool 3: is this company hiring? Greenhouse and Lever expose public JSON
keyed by a company slug; failing both, look for a careers page on the domain.
Indeed, Glassdoor and LinkedIn Jobs are checked too, via Olostep, but only as
a presence signal - role titles keep coming from Greenhouse/Lever, which hand
them back as clean structured JSON."""

from __future__ import annotations

import asyncio
from typing import Optional

import httpx

from app.core.config import CAREERS_PATHS, HIRING_KEYWORDS, settings
from app.schemas.dossier import HiringResult
from app.services.olostep_client import search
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
    )


async def _probe_careers_page(
    domain: str, client: httpx.AsyncClient
) -> Optional[HiringResult]:
    for path in CAREERS_PATHS:
        try:
            response = await client.get(f"https://{domain}{path}")
        except httpx.HTTPError:
            continue
        if response.status_code != 200:
            continue
        body = response.text[: settings.max_homepage_bytes].lower()
        if any(keyword in body for keyword in HIRING_KEYWORDS):
            return HiringResult(
                is_hiring=True,
                # Deliberately None, not 0: we found a page, we did not count roles.
                open_roles=None,
                source="careers-page",
                careers_url=str(response.url),
            )
    return None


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
    hits = await search(query, client)
    return next((hit.url for hit in hits if host_filter in hit.url), None)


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
        _probe_careers_page(domain, client),
        *(
            _probe_olostep_platform(host_filter, query.format(name=name), client)
            for _, host_filter, query in _OLOSTEP_HIRING_PLATFORMS
        ),
        return_exceptions=True,
    )
    primary_results, platform_results = results[:3], results[3:]

    primary = next((r for r in primary_results if isinstance(r, HiringResult)), None)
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
