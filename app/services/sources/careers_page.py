"""The company's own careers page: the fallback when no ATS board answers,
and the place an org publishes which ATS it actually uses.
"""

from __future__ import annotations

import re
from typing import Optional

import httpx
from pydantic import BaseModel, Field

from app.core.config import CAREERS_PATHS, HIRING_KEYWORDS, settings
from app.core.llm.base import BaseLLMProvider
from app.schemas.dossier import HiringResult, RolePosting
from app.services.olostep_client import scrape
from app.services.sources.base import (
    PerRoleUrl,
    SourceCapabilities,
    SourceContext,
    SourceTier,
)

# A careers page commonly links straight to the ATS it actually uses, under
# the org's real platform slug - not a guess, ground truth published by the
# company itself.
_ATS_LINK_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("greenhouse", re.compile(r"(?:boards|job-boards)\.greenhouse\.io/([\w-]+)", re.IGNORECASE)),
    ("lever", re.compile(r"jobs\.lever\.co/([\w-]+)", re.IGNORECASE)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w-]+)", re.IGNORECASE)),
)


def discover_ats_link(html: str) -> Optional[tuple[str, str]]:
    for platform, pattern in _ATS_LINK_PATTERNS:
        match = pattern.search(html)
        if match:
            return platform, match.group(1)
    return None


class CareersPage:
    name = "careers-page"
    tier = SourceTier.careers_page
    # Titles are read out of scraped markdown, which never carries a link
    # per role.
    capabilities = SourceCapabilities(per_role_url=PerRoleUrl.none)

    async def scan(
        self, ctx: SourceContext
    ) -> tuple[Optional[HiringResult], Optional[tuple[str, str]]]:
        """(keyword-hit result, discovered ATS link), from the first careers
        path that yields either. Same "found a page, didn't verify deeply"
        rigor as the keyword hit; the ATS link, when present, is what lets
        the caller replace a domain-guessed slug with the real one."""
        for path in CAREERS_PATHS:
            try:
                response = await ctx.client.get(f"https://{ctx.domain}{path}")
            except httpx.HTTPError:
                continue
            if response.status_code != 200:
                continue
            body = response.text[: settings.max_homepage_bytes]
            ats_link = discover_ats_link(body)
            careers_result = None
            if any(keyword in body.lower() for keyword in HIRING_KEYWORDS):
                careers_result = HiringResult(
                    is_hiring=True,
                    # Deliberately None, not 0: we found a page, we did not count roles.
                    open_roles=None,
                    source=self.name,
                    careers_url=str(response.url),
                )
            if careers_result or ats_link:
                return careers_result, ats_link
        return None, None

    async def fetch(self, ctx: SourceContext) -> Optional[HiringResult]:
        result, _ = await self.scan(ctx)
        return result


source = CareersPage()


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
