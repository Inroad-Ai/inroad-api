"""Agents research on a goal. For explore and general, which have no search of their own,
it starts when the goal is made and again when what it is about changes. On every journey
a person can run it again or press one of the next steps it suggested."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.rate_limit import enforce
from app.core.rate_limit_policies import GOAL_RESEARCH_PER_USER
from app.db import pipeline_run as pipeline_run_db
from app.goals import service as goals_service
from app.goals.schemas import GoalOut
from app.models.goal import Goal
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.services import gates
from app.pipelines.meet_people.services import runs as meet_runs
from app.schemas.agents import (
    FindingOut,
    GoalResults,
    PlanStatusOut,
    ResearchOut,
    SuggestionOut,
)
from app.services import agent_capability, agent_handoff, agent_results, agents_client

logger = logging.getLogger(__name__)

# Journeys whose work is only agents': no run of inroad-api's own.
AGENT_ONLY = frozenset({"explore", "general"})
_NO_SUCH_STEP = AppError("no_such_step", "That next step is no longer there.", status_code=422)


async def _start(*, user_id: UUID, goal: Goal | GoalOut, trigger: str, request: str | None) -> None:
    # Every way a run starts, the goal being made included, spends the same allowance.
    await enforce(GOAL_RESEARCH_PER_USER, str(user_id))
    capability = await agent_capability.mint(
        user_id, ttl_seconds=agent_capability.AGENT_RUN_TTL_SECONDS
    )
    await agents_client.start_goal_plan(
        user_id=user_id,
        goal_id=goal.id,
        journey=goal.journey,
        trigger=trigger,
        capability=capability,
        request=request,
    )


async def start_on_create(*, user_id: UUID, goal: Goal | GoalOut) -> None:
    """Never raises: the goal is saved, and the goal page can run the research."""
    if goal.journey not in AGENT_ONLY or goal.status != "active" or not agent_handoff.enabled():
        return
    try:
        await _start(user_id=user_id, goal=goal, trigger="goal_created", request=None)
    except AppError as exc:
        logger.warning("goal research not started for user %s: %s", user_id, exc.code)


async def _stop_people_search(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> None:
    """The search running for the goal as it was: whoever it finds is for the old goal."""
    run = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=goal_id, kind=meet_runs.KIND
    )
    if run is not None:
        await meet_runs.stop_run(db, user_id=user_id, run=run, keep=False)


async def restart_on_edit(db: AsyncSession, *, user_id: UUID, goal: Goal) -> None:
    """Never raises: the edit is saved, and the goal page can run the research."""
    if goal.journey == "general":
        await _stop_people_search(db, user_id=user_id, goal_id=goal.id)
    if goal.journey not in AGENT_ONLY or goal.status != "active" or not agent_handoff.enabled():
        return
    try:
        await _start(user_id=user_id, goal=goal, trigger="goal_changed", request=None)
    except AppError as exc:
        logger.warning("goal research not restarted for user %s: %s", user_id, exc.code)


async def overview(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> ResearchOut:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    results = await agent_results.results(db, user_id=user_id, goal_id=goal_id)
    if not agent_handoff.enabled():
        return ResearchOut(
            plan=PlanStatusOut(status="unavailable"), suggestions=[], results=results
        )
    try:
        read = await agents_client.goal_plan(user_id=user_id, goal_id=goal_id)
        plan = PlanStatusOut.model_validate(read)
        found = await agents_client.goal_suggestions(user_id=user_id, goal_id=goal_id)
    except AppError:
        return ResearchOut(
            plan=PlanStatusOut(status="unavailable"), suggestions=[], results=results
        )
    findings = _findings(read.get("findings") or [], results)
    await _name_people(db, user_id=user_id, goal_id=goal_id, findings=findings)
    return ResearchOut(
        plan=plan,
        suggestions=[SuggestionOut(label=s["label"], reason=s["reason"]) for s in found],
        results=results,
        findings=findings,
    )


def _findings(found: list[dict[str, Any]], results: GoalResults) -> list[FindingOut]:
    """Those with a usable source that the results do not list already."""
    listed = {i.name.lower() for i in results.items}
    listed |= {i.person.lower() for i in results.items if i.person}
    shown = []
    for raw in found:
        try:
            finding = FindingOut.model_validate(raw)
        except ValidationError:
            logger.warning("a research finding was not usable, left out")
            continue
        if finding.name.lower() not in listed:
            shown.append(finding)
    return shown


async def _name_people(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, findings: list[FindingOut]
) -> None:
    """Says which people found are already in the goal, so they can be written to. Someone
    of that name at another organization is not them, and a name two of the goal's people
    share could be either one, so it names nobody."""
    found = [f for f in findings if f.kind == "person"]
    if not found:
        return
    held = await meet_db.people_by_name(
        db, user_id=user_id, goal_id=goal_id, names={gates.norm_name(f.name) for f in found}
    )
    for finding in found:
        same = [
            (person_id, has_email)
            for person_id, has_email, org in held.get(gates.norm_name(finding.name), [])
            if not gates.other_org(finding.org, org)
        ]
        if len(same) == 1:
            finding.person_id, finding.has_email = same[0]


async def run(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    suggestion: int | None,
    label: str | None = None,
) -> None:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if not agent_handoff.enabled():
        raise agents_client.AGENTS_UNAVAILABLE
    request = None
    if suggestion is not None:
        found = await agents_client.goal_suggestions(user_id=user_id, goal_id=goal_id)
        if suggestion >= len(found) or (label is not None and found[suggestion]["label"] != label):
            raise _NO_SUCH_STEP
        request = str(found[suggestion]["objective"])
    await _start(user_id=user_id, goal=goal, trigger="suggestion", request=request)
