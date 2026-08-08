"""Tool 3: is this company hiring?

Three probes, cheapest signal first: the two big ATS boards (Greenhouse,
Lever) expose public JSON keyed by a company slug, and failing that we look
for a careers page on the company's own domain.

The probes themselves run concurrently via asyncio.gather - the same trick the
orchestrator uses one level up, nested here because these three are
independent too.
"""

from __future__ import annotations

import asyncio
from typing import Optional

import httpx

from app.core.config import CAREERS_PATHS, HIRING_KEYWORDS, settings
from app.schemas.dossier import HiringResult
from app.utils.domain import company_slug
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


async def check_hiring(
    domain: str, client: Optional[httpx.AsyncClient] = None
) -> HiringResult:
    """Return the strongest hiring signal we can find, or an empty negative."""
    client = client or get_client()
    slug = company_slug(domain)

    # return_exceptions keeps one dead probe from cancelling the other two,
    # exactly as the orchestrator does for the three top-level tools.
    results = await asyncio.gather(
        _probe_greenhouse(slug, client),
        _probe_lever(slug, client),
        _probe_careers_page(domain, client),
        return_exceptions=True,
    )

    for result in results:
        if isinstance(result, HiringResult):
            return result

    return HiringResult(is_hiring=False, open_roles=None, source=None)
