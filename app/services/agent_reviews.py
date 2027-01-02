"""Hands users to inroad-agents for the daily review. Agents can't start work
for a user on its own: every internal tool needs a capability minted here.

Everyone with an active goal who signed in within ACTIVE_WITHIN, did not turn
the review off and, with billing on, has Pro or credits. A capped number per run,
each started at a different moment of the window. A manual run is for one user,
never everyone."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import credits
from app.core.errors import AppError
from app.core.settings import settings
from app.db import settings as settings_db
from app.db import users as users_db
from app.goals import db as goals_db
from app.services import agent_capability, agents_client

logger = logging.getLogger(__name__)

# Nobody who stopped using IntroLee keeps getting drafts written and searches run.
ACTIVE_WITHIN = timedelta(days=14)


async def start_review_for(db: AsyncSession, *, user_id: UUID, delay_seconds: int = 0) -> None:
    # The review starts after its delay, so the capability has to last that long too.
    capability = await agent_capability.mint(
        user_id, ttl_seconds=delay_seconds + agent_capability.AGENT_RUN_TTL_SECONDS
    )
    await agents_client.start_review(
        user_id=user_id, capability=capability, delay_seconds=delay_seconds
    )


async def start_daily_reviews(db: AsyncSession) -> int:
    if not (settings.agents_daily_review_enabled and agents_client.available()):
        return 0
    turned_off = await settings_db.users_without_daily_review(db)
    active = await users_db.users_signed_in_since(db, since=datetime.now(UTC) - ACTIVE_WITHIN)
    users = [
        u for u in await goals_db.users_with_active_goals(db) if u in active and u not in turned_off
    ]
    allowed = await credits.may_work_automatically(db, users)
    users = [u for u in users if u in allowed]
    users = users[: settings.agents_daily_review_max_users]
    spread = settings.agents_daily_review_spread_seconds
    started = 0
    for index, user_id in enumerate(users):
        delay = (index * spread) // len(users) if spread else 0
        try:
            await start_review_for(db, user_id=user_id, delay_seconds=delay)
        except AppError as exc:  # one user's failure must not stop the others
            logger.warning("daily review hand-off failed for a user: %s", exc.code)
            continue
        started += 1
    return started
