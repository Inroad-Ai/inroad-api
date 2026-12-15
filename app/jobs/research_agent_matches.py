"""arq job: researches the matches inroad-agents saved, a few at a time like
the fixed match pipeline's research pool, so sourcing's run and status quotas
hold. Each company fills in as its own research finishes."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

from app.core.settings import settings
from app.db.session import async_session_factory
from app.services import agent_research
from app.services import companies as companies_service
from app.services.sourcing_research import research_via_sourcing

logger = logging.getLogger(__name__)

# Up to 6 companies at 2 at a time, each up to sourcing's research timeout.
TIMEOUT_SECONDS = 60 * 60


async def research_agent_matches(
    ctx: dict[str, Any], user_id: str, goal_id: str, domains: list[str]
) -> int:
    slots = asyncio.Semaphore(settings.match_research_concurrency)
    redis = ctx.get("redis")

    async def outcome(domain: str, state: str) -> None:
        if redis is not None:
            await agent_research.mark(
                redis, user_id=user_id, goal_id=goal_id, domains=[domain], state=state
            )

    async def one(domain: str) -> bool:
        async with slots:
            try:
                dossier = await research_via_sourcing(domain)
            except Exception as exc:  # noqa: BLE001 - one unreadable domain drops only that company
                logger.warning("agent match research failed for %s: %s", domain, type(exc).__name__)
                await outcome(domain, agent_research.FAILED)
                return False
        async with async_session_factory() as db:
            await companies_service.save_research_result(
                db, user_id=UUID(user_id), dossier=dossier, goal_id=UUID(goal_id)
            )
        await outcome(domain, agent_research.DONE)
        return True

    return sum(await asyncio.gather(*(one(domain) for domain in domains)))
