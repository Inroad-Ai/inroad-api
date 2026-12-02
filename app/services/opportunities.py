"""The Opportunities page: intelligence ranks stored ATS postings for the
signed-in user. Only the user id and the same profile snapshot the sync
sends leave for intelligence, and nothing is stored here."""

from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.schemas.opportunities import OpportunitiesOut
from app.services.intelligence_client import IntelligenceClient, IntelligenceError
from app.services.opportunity_sync import build_profile

logger = logging.getLogger(__name__)

_UNAVAILABLE = AppError(
    "opportunities_unavailable",
    "Opportunities are unavailable right now",
    status_code=503,
)


async def list_opportunities(
    db: AsyncSession,
    *,
    user_id: UUID,
    limit: int,
    intelligence_factory: Callable[[], IntelligenceClient] = IntelligenceClient.from_settings,
) -> OpportunitiesOut:
    """Alerts consent gates the sync, not ranking: the page is open to
    every signed-in user, so the profile is built and sent each time."""
    profile = await build_profile(db, user_id=user_id)
    intelligence = intelligence_factory()
    try:
        return await intelligence.opportunities(user_id, limit, profile=profile)
    except IntelligenceError as exc:
        logger.warning(
            "opportunities.intelligence_unavailable",
            extra={"extra_fields": {"reason": str(exc)}},
        )
        raise _UNAVAILABLE from None
    finally:
        await intelligence.aclose()
