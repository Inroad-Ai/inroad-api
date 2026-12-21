"""Hands a goal run to inroad-agents. The run stays `running`; agents saves
results through /internal/v1 and finishes it. With INROAD_AGENTS_ENABLED off
nothing here runs and the journey's fixed pipeline does the work."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.jobs.pipeline_job import HANDED_OFF
from app.jobs.timeouts import JOB_TIMEOUT_SECONDS
from app.services import agent_capability, agents_client
from app.services.agent_tools import AGENTS


def enabled() -> bool:
    return settings.agents_enabled and bool(settings.agents_base_url)


async def hand_off(
    db: AsyncSession, *, run_id: UUID, user_id: UUID, goal_id: UUID, journey: str, kind: str
) -> object:
    await pipeline_run_db.mark_handed_off(db, user_id=user_id, run_id=run_id, to=AGENTS)
    capability = await agent_capability.mint(
        user_id, ttl_seconds=max(JOB_TIMEOUT_SECONDS, agent_capability.AGENT_RUN_TTL_SECONDS)
    )
    await agents_client.start_plan(
        user_id=user_id,
        goal_id=goal_id,
        run_id=run_id,
        journey=journey,
        kind=kind,
        capability=capability,
    )
    return HANDED_OFF
