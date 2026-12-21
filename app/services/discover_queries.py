"""Discover query cards: sourcing owns the catalog, intelligence ranks a card's
matches for the signed-in user. Only the card's filters, the user id and, for
the user, the same profile snapshot the sync sends leave for
intelligence. Profile chips are built here from the user's own profile."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.core.settings import settings
from app.db import companies as companies_db
from app.db import profiles as profiles_db
from app.db.cache import TTLCache
from app.journeys.job_seeker import service as job_seeker_service
from app.schemas.discover import (
    AvailableFilters,
    ChipsOut,
    DiscoverQueryOut,
    DiscoverQueryResultsOut,
    DiscoverResultItem,
    FilterValue,
    SaveResultsIn,
    SaveResultsOut,
)
from app.schemas.intelligence import IntelligenceProfile
from app.schemas.sourcing import SourcingOpportunity, SourcingOpportunityRequest
from app.services import ai_chips, match_discovery, match_scoring, profile_chips, research_jobs
from app.services import companies as companies_service
from app.services.intelligence_client import IntelligenceClient, IntelligenceError
from app.services.opportunity_sync import build_profile
from app.services.profile_chips import PROFILE_PREFIX
from app.services.sourcing_client import SourcingClient, SourcingError, SourcingRunNotFound
from app.utils.countries import country_name
from app.utils.domain import is_valid_domain, normalize_domain

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 20
MAX_INTEL_LIMIT = 50
MAX_INDEX_RESULTS = 50
MAX_ROLES = 4
# Sourcing's evidence types that are something to apply to, as result signals.
_SIGNAL_OF_EVIDENCE = {"open_role": "job_posting", "hiring_post": "hiring_post"}
_local = TTLCache(ttl_seconds=settings.chip_results_cache_ttl_seconds)


def _unavailable(exc: Exception) -> AppError:
    logger.warning("discover.unavailable", extra={"extra_fields": {"error": type(exc).__name__}})
    return AppError(
        "discover_unavailable",
        "Discover queries are unavailable right now. Try again shortly.",
        status_code=503,
    )


async def list_queries(
    category: str | None = None,
    *,
    sourcing_factory: Callable[[], SourcingClient] = SourcingClient.from_settings,
) -> list[DiscoverQueryOut]:
    try:
        client = sourcing_factory()
        try:
            return await client.list_domain_queries(category)
        finally:
            await client.aclose()
    except SourcingError as exc:
        raise _unavailable(exc) from None


async def list_chips(
    db: AsyncSession,
    user_id: UUID,
    *,
    sourcing_factory: Callable[[], SourcingClient] = SourcingClient.from_settings,
) -> ChipsOut:
    """AI chips when the model is up, else plain profile chips. The catalog is
    read only when the profile is too thin, and if it is down the personalized
    chips still return."""
    data = profile_chips.chip_input(await profiles_db.get_profile_by_user_id(db, user_id=user_id))
    ai = await ai_chips.get_or_generate(data)
    if ai:
        return ChipsOut(chips=ai, complete=True, missing_fields=profile_chips.missing_fields(data))
    chips = profile_chips.build_chips(data)
    if chips.complete:
        return chips
    try:
        catalog = await list_queries(sourcing_factory=sourcing_factory)
    except AppError:
        return chips
    return profile_chips.build_chips(data, catalog)


async def profile_chip_filters(
    db: AsyncSession, user_id: UUID, slug: str
) -> dict[str, FilterValue] | None:
    """Filters of one of the user's own chips, or None if the slug is not one."""
    data = profile_chips.chip_input(await profiles_db.get_profile_by_user_id(db, user_id=user_id))
    for chip in profile_chips.personalized_chips(data):
        if chip.slug == slug:
            return chip.filters
    return await ai_chips.cached_filters(data, slug)


async def profile_for(db: AsyncSession, user_id: UUID) -> IntelligenceProfile | None:
    """The snapshot to rank with, from the person's default job search. Alerts
    consent gates the sync, not ranking."""
    goal = await job_seeker_service.current_default_goal(db, user_id=user_id)
    if goal is None:
        return None
    return await build_profile(db, user_id=user_id, goal_id=goal.id)


def as_list(value: FilterValue | None) -> list[str]:
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, list):
        return [str(v) for v in value if str(v).strip()]
    return [str(value)] if str(value).strip() else []


@dataclass(frozen=True)
class SearchTerms:
    """A chip's filters as search words: only generic ones, safe to send out."""

    roles: list[str]
    keywords: list[str]
    locations: list[str]
    remote: bool


def search_terms(filters: dict[str, FilterValue]) -> SearchTerms:
    """Keywords stand in when a chip names no role."""
    keywords = match_discovery.generic(as_list(filters.get("keywords")), limit=6, max_chars=40)
    roles = match_discovery.generic(
        as_list(filters.get("role_keyword")), limit=MAX_ROLES, max_chars=80
    )
    city = as_list(filters.get("city"))[:1]
    country = [
        (country_name(c) or c) if len(c) == 2 else c for c in as_list(filters.get("country"))[:1]
    ]
    return SearchTerms(
        roles=roles or keywords[:MAX_ROLES],
        keywords=keywords,
        locations=match_discovery.generic(city + country, limit=2, max_chars=60),
        remote=filters.get("workplace") == "remote",
    )


def index_request(filters: dict[str, FilterValue], limit: int) -> SourcingOpportunityRequest | None:
    """The chip as an opportunity index search, or None when it names no role or keyword."""
    terms = search_terms(filters)
    if not terms.roles:
        return None
    return SourcingOpportunityRequest(
        roles=terms.roles,
        keywords=terms.keywords,
        locations=terms.locations,
        remote=terms.remote,
        limit=min(limit * 2, MAX_INDEX_RESULTS),
    )


def opportunity_to_item(found: SourcingOpportunity) -> DiscoverResultItem | None:
    """The company's best opening as a result; sourcing orders its evidence best
    first. None when it holds only funding news, which is not a job result."""
    best = next(
        (e for e in found.evidence if e.url and e.evidence_type in _SIGNAL_OF_EVIDENCE), None
    )
    if best is None or best.url is None:
        return None
    countries = best.countries or found.countries
    return DiscoverResultItem(
        domain=found.domain,
        signal_id=uuid5(NAMESPACE_URL, best.url),
        signal_type=_SIGNAL_OF_EVIDENCE[best.evidence_type],
        title=best.title,
        url=best.url,
        excerpt=best.excerpt,
        score=0.0,
        reasons=[],
        signal_count=1,
        posting_city=best.locations[0] if best.locations else None,
        posting_country=countries[0] if countries else None,
        workplace_type=best.workplace_type,
        posting_date=best.event_at.date() if best.event_at else None,
    )


def score_items(items: list[DiscoverResultItem], profile: IntelligenceProfile) -> None:
    for item in items:
        score, reasons, meta = match_scoring.score_chip_result(item, profile)
        item.score = score / 100
        item.reasons = reasons
        item.matched_skills = meta.matched_skills
        item.seniority = meta.seniority
        item.workplace_type = meta.workplace_type
        item.score_breakdown = meta.breakdown


_FILL = (
    "posting_city",
    "posting_country",
    "workplace_type",
    "seniority",
    "posting_date",
    "score_breakdown",
)


def merge_by_domain(
    intel: list[DiscoverResultItem], index: list[DiscoverResultItem], *, scored: bool
) -> list[DiscoverResultItem]:
    """One item per domain. Scored, the higher score wins; otherwise the
    intelligence item. Either way the winner's gaps are filled from the other."""
    merged: dict[str, DiscoverResultItem] = {}
    for item in [*intel, *index]:
        current = merged.get(item.domain)
        if current is None:
            merged[item.domain] = item
            continue
        keep, other = (item, current) if scored and item.score > current.score else (current, item)
        for name in _FILL:
            if getattr(keep, name) is None:
                setattr(keep, name, getattr(other, name))
        if not keep.matched_skills:
            keep.matched_skills = other.matched_skills
        merged[item.domain] = keep
    return list(merged.values())


def build_available_filters(items: list[DiscoverResultItem]) -> AvailableFilters:
    dates = [i.posting_date for i in items if i.posting_date]
    return AvailableFilters(
        locations=sorted({i.posting_city for i in items if i.posting_city}),
        skills_found=sorted({s for i in items for s in i.matched_skills}),
        seniority_levels=sorted({i.seniority for i in items if i.seniority}),
        work_modes=sorted({i.workplace_type for i in items if i.workplace_type}),
        date_range_start=min(dates) if dates else None,
        date_range_end=max(dates) if dates else None,
    )


def _cache_key(user_id: UUID, slug: str, limit: int, profile: IntelligenceProfile | None) -> str:
    who = profile.model_dump_json() if profile else ""
    digest = hashlib.sha256(f"{limit}:{who}".encode()).hexdigest()[:16]
    return f"inroad:chip-results:{user_id}:{slug}:{digest}"


async def _cache_read(key: str) -> DiscoverQueryResultsOut | None:
    local = _local.get(key)
    if local is not None:
        return local
    try:
        raw = await get_arq_pool().get(key)
    except (RuntimeError, RedisError, OSError):
        return None
    if not raw:
        return None
    try:
        out = DiscoverQueryResultsOut.model_validate_json(raw)
    except ValueError:
        return None
    _local.set(key, out)
    return out


async def _cache_write(key: str, out: DiscoverQueryResultsOut) -> None:
    _local.set(key, out)
    try:
        ttl = max(1, int(settings.chip_results_cache_ttl_seconds))
        await get_arq_pool().set(key, out.model_dump_json(), ex=ttl)
    except (RuntimeError, RedisError, OSError) as exc:
        logger.warning("chip results not stored in redis: %s", type(exc).__name__)


async def resolve_filters(
    db: AsyncSession,
    user_id: UUID,
    slug: str,
    *,
    sourcing_factory: Callable[[], SourcingClient] = SourcingClient.from_settings,
) -> dict[str, FilterValue]:
    """The chip's filters, always from the server so callers cannot invent searches."""
    if slug.startswith(PROFILE_PREFIX):
        filters = await profile_chip_filters(db, user_id, slug)
        if filters is None:
            raise AppError("query_not_found", "No such discover query.", status_code=404)
        return filters
    try:
        sourcing = sourcing_factory()
        try:
            return (await sourcing.get_domain_query(slug)).filters
        finally:
            await sourcing.aclose()
    except SourcingRunNotFound:
        raise AppError("query_not_found", "No such discover query.", status_code=404) from None
    except SourcingError as exc:
        raise _unavailable(exc) from None


async def _query_intelligence(
    user_id: UUID,
    filters: dict[str, FilterValue],
    limit: int,
    profile: IntelligenceProfile | None,
    factory: Callable[[], IntelligenceClient],
) -> DiscoverQueryResultsOut:
    client = factory()
    try:
        return await client.query_results(user_id, filters, limit, profile)
    finally:
        await client.aclose()


async def _query_index(
    request: SourcingOpportunityRequest | None, factory: Callable[[], SourcingClient]
) -> list[SourcingOpportunity]:
    if request is None:
        return []
    client = factory()
    try:
        return (await client.search_opportunities(request)).items
    finally:
        await client.aclose()


async def run_query(
    user_id: UUID,
    slug: str,
    limit: int | None = None,
    *,
    profile: IntelligenceProfile | None = None,
    filters: dict[str, FilterValue] | None = None,
    refresh: bool = False,
    sourcing_factory: Callable[[], SourcingClient] = SourcingClient.from_settings,
    intelligence_factory: Callable[[], IntelligenceClient] = IntelligenceClient.from_settings,
) -> DiscoverQueryResultsOut:
    """Intelligence and the job index answer at once; either may fail alone.
    `filters` are a profile chip's own; without them the card comes from sourcing."""
    limit = limit or DEFAULT_LIMIT
    key = _cache_key(user_id, slug, limit, profile)
    if not refresh:
        hit = await _cache_read(key)
        if hit is not None:
            return hit.model_copy(update={"cached": True})
    if filters is None:
        try:
            sourcing = sourcing_factory()
            try:
                card = await sourcing.get_domain_query(slug)
            finally:
                await sourcing.aclose()
        except SourcingRunNotFound:
            raise AppError("query_not_found", "No such discover query.", status_code=404) from None
        except SourcingError as exc:
            raise _unavailable(exc) from None
        filters = card.filters
    intel, jobs = await asyncio.gather(
        _query_intelligence(
            user_id, filters, min(limit * 2, MAX_INTEL_LIMIT), profile, intelligence_factory
        ),
        _query_index(index_request(filters, limit), sourcing_factory),
        return_exceptions=True,
    )
    failed = [r for r in (intel, jobs) if isinstance(r, BaseException)]
    for err in failed:
        if not isinstance(err, IntelligenceError | SourcingError):
            raise err
    if len(failed) == 2:
        raise _unavailable(failed[0])  # type: ignore[arg-type]
    intel_items = [] if isinstance(intel, BaseException) else intel.items
    found = [] if isinstance(jobs, BaseException) else jobs
    index_items = [i for o in found if (i := opportunity_to_item(o)) is not None]
    for err in failed:
        logger.warning("discover.partial", extra={"extra_fields": {"error": type(err).__name__}})
    if profile is not None:
        score_items(intel_items, profile)
        score_items(index_items, profile)
    merged = merge_by_domain(intel_items, index_items, scored=profile is not None)
    if profile is not None:
        merged.sort(key=lambda i: i.score, reverse=True)
    base = intel if not isinstance(intel, BaseException) else None
    out = DiscoverQueryResultsOut(
        personalized=bool(base.personalized) if base else profile is not None,
        applied_filters=base.applied_filters if base else filters,
        ignored_filters=base.ignored_filters if base else [],
        matched=len(merged),
        truncated=bool(base and base.truncated) or len(merged) > limit,
        items=merged[:limit],
        available_filters=build_available_filters(merged),
        cached=False,
        cached_at=datetime.now(UTC),
    )
    if not failed:
        await _cache_write(key, out)
    return out


async def save_results(
    db: AsyncSession, user_id: UUID, body: SaveResultsIn, *, redis: Any | None = None
) -> SaveResultsOut:
    """Saves each new company, then queues research for just those when asked."""
    goal = await job_seeker_service.default_goal(db, user_id=user_id)
    saved = await companies_db.list_domains(db, user_id=user_id, goal_id=goal.id)
    fresh: list[str] = []
    for item in body.items:
        domain = normalize_domain(item.domain)
        if domain in saved or domain in fresh or not is_valid_domain(domain):
            continue
        await companies_service.save_matched_company(
            db,
            user_id=user_id,
            goal_id=goal.id,
            domain=domain,
            matched_role_title=item.title,
            matched_role_url=item.url,
            matched_posted_text=None,
            fit_score=item.fit_score,
            fit_reasons=item.fit_reasons,
            match_source="discover",
        )
        fresh.append(domain)
    can_research = (
        settings.research_backend == "sourcing" and settings.research_orchestration == "job"
    )
    researching = body.research and can_research and bool(fresh)
    if researching:
        pool = redis if redis is not None else get_arq_pool()
        for domain in fresh:
            await research_jobs.start(pool, user_id=user_id, goal_id=goal.id, domain=domain)
    return SaveResultsOut(
        saved=len(fresh), already_saved=len(body.items) - len(fresh), researching=researching
    )
