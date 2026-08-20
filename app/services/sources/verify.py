"""Does a posting's apply link actually serve that posting?

A source hands back a url as though it were a fact. It is a claim. Ashby
builds `jobs.ashbyhq.com/{slug}/{id}` for every org whether or not that org
serves a hosted board, and for the ones that do not, every link 404s while
the feed keeps returning full role data.

The check is the same for every platform and asks the only question that
matters: fetch the url, and see whether the page contains the role's title.
Nothing here reads a vendor's config or sniffs a meta tag.

Two rules this depends on:

- Status codes cannot be trusted. Ashby's not-found page returns 200, because
  the board is a single-page app that renders its own error client side.
- A board either renders postings or it does not, so one posting is sampled
  per board and the verdict covers the rest. That keeps 116 roles at one
  request rather than 116.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Optional

import httpx

from app.core.config import settings
from app.schemas.dossier import ApplyUrlState, HiringResult, RolePosting
from app.services.sources.base import PerRoleUrl, SourceCapabilities

logger = logging.getLogger(__name__)

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0 Safari/537.36"
    )
}

# Enough of a title to be unambiguous on a page, short enough to survive the
# truncation and decoration a board applies to its own headings.
_TITLE_PREFIX_CHARS = 40

_WHITESPACE = re.compile(r"\s+")


def _normalize(value: str) -> str:
    return _WHITESPACE.sub(" ", html.unescape(value)).strip().casefold()


async def resolves_to(
    url: str, expected_title: str, client: httpx.AsyncClient
) -> Optional[bool]:
    """True if the page names the role, False if it does not, None if the
    check could not be made.

    None rather than False on any transport failure, because a bot block or a
    timeout says nothing about whether the posting exists, and treating it as
    dead would take a working link away.
    """
    title = _normalize(expected_title)[:_TITLE_PREFIX_CHARS]
    if not title:
        return None
    try:
        response = await client.get(
            url,
            headers=_BROWSER_HEADERS,
            follow_redirects=True,
            timeout=settings.service_timeout,
        )
    except httpx.HTTPError as exc:
        logger.info("apply-url check inconclusive for %s: %s", url, exc)
        return None
    if response.status_code >= 400:
        return False
    return title in _normalize(response.text)


def _state_for(renders: Optional[bool]) -> ApplyUrlState:
    if renders is True:
        return ApplyUrlState.board
    if renders is False:
        return ApplyUrlState.fallback
    return ApplyUrlState.unverified


async def verify_apply_urls(
    result: HiringResult,
    capabilities: SourceCapabilities,
    client: httpx.AsyncClient,
) -> HiringResult:
    """Stamp every posting with what is known about its apply link.

    Does not rewrite any url. Recording the verdict and acting on it are
    deliberately separate steps, so the verdict can be measured against real
    boards before it starts changing what a user is sent to.
    """
    if not result.role_postings:
        return result

    if capabilities.per_role_url is PerRoleUrl.none:
        return _stamp(result, ApplyUrlState.fallback)

    sample = next((p for p in result.role_postings if p.url), None)
    if sample is None:
        return _stamp(result, ApplyUrlState.fallback)

    renders = await resolves_to(sample.url, sample.title, client)
    state = _state_for(renders)
    logger.info(
        "apply-url check: source=%s renders=%s state=%s roles=%d url=%s",
        result.source,
        renders,
        state.value,
        len(result.role_postings),
        sample.url,
    )
    return _stamp(result, state)


def _stamp(result: HiringResult, state: ApplyUrlState) -> HiringResult:
    stamped: list[RolePosting] = [
        posting.model_copy(update={"apply_url_state": state})
        for posting in result.role_postings
    ]
    return result.model_copy(update={"role_postings": stamped})
