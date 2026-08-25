"""Shared shapes every job source implements.

A source answers one question: what roles is this company advertising, and
where does each one apply. Sources differ in what they can answer with, so
the differences are declared here as data rather than encoded as branches in
the orchestrator.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

import httpx
from bs4 import BeautifulSoup

from app.schemas.dossier import HiringResult, RolePosting


class SourceTier(StrEnum):
    """What a source costs and how far it can be trusted.

    `ats` is a company's own applicant tracking system: free public JSON, and
    a listing there is a requisition someone is paying to keep open.
    `careers_page` is the company's own page, which needs rendering and an
    LLM to read. `aggregator` is a third-party board, billed per call and the
    place fake listings collect.
    """

    ats = "ats"
    careers_page = "careers_page"
    aggregator = "aggregator"


class PerRoleUrl(StrEnum):
    """Where a source's per-role link comes from, which decides whether it
    can be trusted without checking.

    `canonical` is a link the platform actually serves. `templated` is one
    the platform builds from a pattern and never checks: Ashby's posting API
    returns `jobs.ashbyhq.com/{slug}/{id}` for every org, including the ones
    that have the hosted board switched off, where that page does not exist.
    `none` is a source that only ever saw a title.
    """

    canonical = "canonical"
    templated = "templated"
    none = "none"


@dataclass(frozen=True)
class SourceCapabilities:
    per_role_url: PerRoleUrl


@dataclass(frozen=True)
class SourceContext:
    """What every source needs to run a probe.

    `slug_is_discovered` records whether `slug` came from a link the company
    published on its own site or from guessing at the domain. A guess can
    land on a different company's board that happens to hold that slug, so
    it is the one that has to be checked before it is trusted.
    """

    domain: str
    slug: str
    company_name: str
    client: httpx.AsyncClient
    slug_is_discovered: bool = False


class JobSource(Protocol):
    name: str
    tier: SourceTier
    capabilities: SourceCapabilities

    async def fetch(self, ctx: SourceContext) -> HiringResult | None: ...


# A large org runs hundreds of open roles; role_postings on the dossier
# holds all of them, so there has to be a ceiling somewhere.
MAX_POSTINGS = 500

# What the company card shows and the synthesis prompt is given. Far smaller
# than MAX_POSTINGS on purpose: this is a summary, not the full list.
SAMPLE_ROLES_LIMIT = 15

# Per posting, not per company - sample_role_descriptions holds up to
# SAMPLE_ROLES_LIMIT of these, so the synthesis prompt sees the requirements
# text for every sampled role without ballooning on one long posting.
_MAX_DESCRIPTION_CHARS = 1200


def clean_description(raw: str | None) -> str | None:
    """HTML-strip and cap a job posting body - synthesis input only, same
    treatment as homepage body_text. Safe on already-plain text too, since
    stripping tags from text with none is a no-op."""
    if not raw:
        return None
    text = BeautifulSoup(raw, "html.parser").get_text(" ", strip=True)
    return text[:_MAX_DESCRIPTION_CHARS] or None


def sample_role_descriptions(
    sample: list[RolePosting],
    jobs_by_id: dict[str, dict[str, Any]],
    extract: Callable[[dict[str, Any]], str | None],
) -> list[str]:
    """ "<title>: <body>" for whichever of the sampled postings actually
    published a description - the source's raw job dicts, matched back by
    the id already captured on each RolePosting."""
    descriptions = []
    for posting in sample:
        job = jobs_by_id.get(posting.external_id or "")
        text = clean_description(extract(job)) if job else None
        if text:
            descriptions.append(f"{posting.title}: {text}")
    return descriptions


def parse_iso_datetime(value: str | None) -> datetime | None:
    """None for anything unparseable: a posting with an unreadable date is
    still a posting, it just has no date."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_epoch_millis(value: int | None) -> datetime | None:
    if not isinstance(value, int):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def most_recent_first(postings: list[RolePosting]) -> list[RolePosting]:
    """Undated postings sort last rather than being dropped - a source that
    publishes no date still lists real roles."""
    return sorted(
        postings,
        key=lambda p: (p.posted_at is not None, p.posted_at or datetime.min.replace(tzinfo=UTC)),
        reverse=True,
    )
