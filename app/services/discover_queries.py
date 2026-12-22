"""Discover query cards: sourcing owns the catalog, intelligence ranks a card's
matches for the signed-in user. Only the card's filters, the user id and, for
the user, the same profile snapshot the sync sends leave for
intelligence. Profile chips are built here from the user's own profile."""

from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import profiles as profiles_db
from app.journeys.job_seeker import service as job_seeker_service
from app.schemas.discover import (
    ChipsOut,
    DiscoverQueryOut,
    DiscoverQueryResultsOut,
    FilterValue,
)
from app.schemas.intelligence import IntelligenceProfile
from app.services import ai_chips, profile_chips
from app.services.intelligence_client import IntelligenceClient, IntelligenceError
from app.services.opportunity_sync import build_profile
from app.services.sourcing_client import SourcingClient, SourcingError, SourcingRunNotFound

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 20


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


async def run_query(
    user_id: UUID,
    slug: str,
    limit: int | None = None,
    *,
    profile: IntelligenceProfile | None = None,
    filters: dict[str, FilterValue] | None = None,
    sourcing_factory: Callable[[], SourcingClient] = SourcingClient.from_settings,
    intelligence_factory: Callable[[], IntelligenceClient] = IntelligenceClient.from_settings,
) -> DiscoverQueryResultsOut:
    """`filters` are a profile chip's own; without them the card comes from sourcing."""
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
    try:
        intelligence = intelligence_factory()
        try:
            return await intelligence.query_results(
                user_id, filters, limit or DEFAULT_LIMIT, profile
            )
        finally:
            await intelligence.aclose()
    except IntelligenceError as exc:
        raise _unavailable(exc) from None
