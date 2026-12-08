"""arq job for a chip's live search. Thin: the work is in services/chip_live_search.py."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from app.db.session import async_session_factory
from app.services import chip_live_search, discover_queries

logger = logging.getLogger(__name__)


async def chip_live_search_job(
    ctx: dict[str, Any], user_id: str, run_id: str, filters: dict[str, Any]
) -> None:
    redis = ctx["redis"]
    try:
        async with async_session_factory() as db:
            profile = await discover_queries.profile_for(db, UUID(user_id))
        await chip_live_search.run(
            redis, user_id=UUID(user_id), run_id=UUID(run_id), filters=filters, profile=profile
        )
    except Exception as exc:
        # The page polls this state; a crash must not leave it searching.
        logger.warning(
            "chip live search crashed", extra={"extra_fields": {"error": type(exc).__name__}}
        )
        await chip_live_search.write(redis, UUID(run_id), UUID(user_id), "failed", [])
