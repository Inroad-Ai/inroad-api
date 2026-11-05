"""arq job: one user's ratings to inroad-intelligence, queued right after
they rate (services/match_ratings.request_sync). The opportunity sync cron
sends anything this missed."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from app.db.session import async_session_factory
from app.services import match_ratings
from app.services.intelligence_client import (
    IntelligenceClient,
    IntelligenceError,
    IntelligenceNotConfigured,
)

logger = logging.getLogger(__name__)

_sessions: match_ratings.Sessions = async_session_factory


async def sync_ratings(ctx: dict[str, Any], user_id: str) -> dict[str, Any]:
    try:
        client = IntelligenceClient.from_settings()
    except IntelligenceNotConfigured:
        return {"configured": False}
    try:
        async with _sessions() as db:
            pushed = await match_ratings.push_user(db, client, user_id=UUID(user_id))
    except IntelligenceError as exc:
        # Recoverable: the cron compares hashes and sends the set again.
        logger.warning("rating sync failed", extra={"extra_fields": {"reason": str(exc)}})
        return {"configured": True, "error": str(exc)}
    finally:
        await client.aclose()
    return {"configured": True, "pushed": pushed}
