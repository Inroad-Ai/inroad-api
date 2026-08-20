"""Shared shapes every job source implements.

A source answers one question: what roles is this company advertising, and
where does each one apply. Sources differ in what they can answer with, so
the differences are declared here as data rather than encoded as branches in
the orchestrator.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Protocol

import httpx

from app.schemas.dossier import HiringResult, RolePosting


class SourceTier(str, Enum):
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


class PerRoleUrl(str, Enum):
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

    async def fetch(self, ctx: SourceContext) -> Optional[HiringResult]: ...


# A large org runs hundreds of open roles and all of them belong on the
# board, but upsert_jobs builds one statement out of whatever it is handed,
# so there has to be a ceiling somewhere.
MAX_POSTINGS = 500

# What the company card shows and the synthesis prompt is given. Far smaller
# than MAX_POSTINGS on purpose: this is a summary, not the board.
SAMPLE_ROLES_LIMIT = 15


def parse_iso_datetime(value: Optional[str]) -> Optional[datetime]:
    """None for anything unparseable: a posting with an unreadable date is
    still a posting, it just has no date."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_epoch_millis(value: Optional[int]) -> Optional[datetime]:
    if not isinstance(value, int):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def most_recent_first(postings: list[RolePosting]) -> list[RolePosting]:
    """Undated postings sort last rather than being dropped - a source that
    publishes no date still lists real roles."""
    return sorted(
        postings,
        key=lambda p: (p.posted_at is not None, p.posted_at or datetime.min.replace(tzinfo=timezone.utc)),
        reverse=True,
    )
