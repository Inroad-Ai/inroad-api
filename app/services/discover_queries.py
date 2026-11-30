"""Discover query cards: sourcing owns the catalog, intelligence ranks a card's
matches for the signed-in user. Only the card's filters, the user id and, for
an opted-in user, the same profile snapshot the sync sends leave for
intelligence."""

from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import opportunity_sync as sync_db
from app.schemas.discover import DiscoverQueryOut, DiscoverQueryResultsOut
from app.schemas.intelligence import IntelligenceProfile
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


async def profile_for(db: AsyncSession, user_id: UUID) -> IntelligenceProfile | None:
    """The snapshot to rank with, only for a user opted in to opportunity
    alerts: the same consent that gates the sync."""
    if not await sync_db.is_opted_in(db, user_id=user_id):
        return None
    return await build_profile(db, user_id=user_id)


async def run_query(
    user_id: UUID,
    slug: str,
    limit: int | None = None,
    *,
    profile: IntelligenceProfile | None = None,
    sourcing_factory: Callable[[], SourcingClient] = SourcingClient.from_settings,
    intelligence_factory: Callable[[], IntelligenceClient] = IntelligenceClient.from_settings,
) -> DiscoverQueryResultsOut:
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
    try:
        intelligence = intelligence_factory()
        try:
            return await intelligence.query_results(
                user_id, card.filters, limit or DEFAULT_LIMIT, profile
            )
        finally:
            await intelligence.aclose()
    except IntelligenceError as exc:
        raise _unavailable(exc) from None
