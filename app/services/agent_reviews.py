"""Hands each user with an active goal to inroad-agents for the daily review.
Agents can't start work for a user on its own: every internal tool needs a
capability minted here."""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import settings
from app.goals import db as goals_db
from app.services import agent_capability, agents_client

logger = logging.getLogger(__name__)

# Long enough for the review's own search plan, which runs up to 15 minutes.
CAPABILITY_TTL_SECONDS = 30 * 60


async def start_daily_reviews(db: AsyncSession) -> int:
    if not (settings.agents_daily_review_enabled and agents_client.available()):
        return 0
    started = 0
    for user_id in await goals_db.users_with_active_goals(db):
        capability = await agent_capability.mint(user_id, ttl_seconds=CAPABILITY_TTL_SECONDS)
        try:
            await agents_client.start_review(user_id=user_id, capability=capability)
        except AppError as exc:  # one user's failure must not stop the others
            logger.warning("daily review hand-off failed for a user: %s", exc.code)
            continue
        started += 1
    return started
