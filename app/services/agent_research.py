"""Research of the companies inroad-agents saved: started on the worker (the
research_agent_matches job), with each company's state kept in Redis as
queued, done or failed, so a project knows when its research is over."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.goals import service as goals_service
from app.models.company import Company
from app.models.research_run import ResearchRun

JOB = "research_agent_matches"
RESEARCHED_JOURNEY = "job_seeker"
QUEUED, DONE, FAILED = "queued", "done", "failed"
# Longer than any research takes; a state older than this is no longer news.
_STATE_TTL_SECONDS = 24 * 60 * 60
# A project's companies at most; each research also starts a sourcing people run.
MAX_PER_REQUEST = 20


def researched() -> ColumnElement[bool]:
    """A company counts as researched once a research run is saved for it,
    even when that research found no profile facts."""
    return exists().where(
        ResearchRun.company_id == Company.id, ResearchRun.user_id == Company.user_id
    )


def _key(user_id: UUID | str, goal_id: UUID | str, domain: str) -> str:
    return f"inroad:agent-research:{user_id}:{goal_id}:{domain}"


async def mark(
    redis: Any, *, user_id: UUID | str, goal_id: UUID | str, domains: list[str], state: str
) -> None:
    for domain in domains:
        await redis.set(_key(user_id, goal_id, domain), state, ex=_STATE_TTL_SECONDS)


async def states(redis: Any, *, user_id: UUID, goal_id: UUID, domains: list[str]) -> dict[str, str]:
    if not domains:
        return {}
    values = await redis.mget([_key(user_id, goal_id, d) for d in domains])
    return {
        d: (v.decode() if isinstance(v, bytes) else v)
        for d, v in zip(domains, values, strict=True)
        if v
    }


async def current(*, user_id: UUID, goal_id: UUID, domains: list[str]) -> dict[str, str]:
    return await states(get_arq_pool(), user_id=user_id, goal_id=goal_id, domains=domains)


async def start(*, user_id: UUID, goal_id: UUID, domains: list[str]) -> None:
    """Marks the companies queued and enqueues one job that researches them."""
    if not domains:
        return
    pool = get_arq_pool()
    await mark(pool, user_id=user_id, goal_id=goal_id, domains=domains, state=QUEUED)
    await pool.enqueue_job(JOB, str(user_id), str(goal_id), domains)


async def request(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, domains: list[str]
) -> list[str]:
    """Research for those of the goal's companies not researched and not
    already queued. Returns the domains queued. Only a job seeker's goal:
    founder customers have their own results screen (as for saves and drafts)."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != RESEARCHED_JOURNEY:
        return []
    wanted = [d.lower() for d in domains][:MAX_PER_REQUEST]
    rows = await db.scalars(
        select(Company.domain).where(
            Company.user_id == user_id,
            Company.goal_id == goal_id,
            Company.domain.in_(wanted),
            ~researched(),
        )
    )
    unresearched = set(rows)
    queued = await states(get_arq_pool(), user_id=user_id, goal_id=goal_id, domains=wanted)
    todo = [d for d in wanted if d in unresearched and queued.get(d) != QUEUED]
    await start(user_id=user_id, goal_id=goal_id, domains=todo)
    return todo
