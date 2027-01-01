"""Everything one goal has running, and the last few things it finished with
what came of them. Runs are rows; company research lives in Redis for two hours."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.db import goal_work as work_db
from app.goals import service as goals_service
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.services import founder_runs, search_ask
from app.schemas.work import WorkItem, WorkKind, WorkOut, WorkStatus
from app.services import research_jobs
from app.utils.domain import company_name

logger = logging.getLogger(__name__)

FINISHED = 5
KINDS: dict[str, WorkKind] = {
    "company_match": "job_search",
    "job_people_find": "contact_search",
    "outreach_draft": "draft",
    "founder_customers": "customer_search",
    "founder_product_read": "product_read",
    "meet_people_find": "people_search",
}
_RESEARCH_STATUS: dict[str, WorkStatus] = {
    "queued": "running",
    "running": "running",
    "complete": "completed",
    "failed": "failed",
}


async def read(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> WorkOut:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    rows = await work_db.list_goal_runs(
        db, user_id=user_id, goal_id=goal_id, kinds=list(KINDS), finished=FINISHED
    )
    items = await run_items(db, user_id=user_id, runs=rows)
    items += await _research_items(user_id=user_id, goal_id=goal_id)
    running = [item for item in items if item.status == "running"]
    finished = [item for item in items if item.status != "running"]
    return WorkOut(
        running=sorted(running, key=lambda item: item.started_at, reverse=True),
        finished=sorted(finished, key=lambda i: i.finished_at or i.started_at, reverse=True)[
            :FINISHED
        ],
    )


async def run_items(db: AsyncSession, *, user_id: UUID, runs: list[PipelineRun]) -> list[WorkItem]:
    """The runs in the order given, each with what it is about and what it found."""
    companies = await work_db.company_domains(
        db, user_id=user_id, ids=_ids(runs, "job_people_find", "company_id")
    )
    people = await work_db.person_names(
        db, user_id=user_id, ids=_ids(runs, "outreach_draft", "person_id")
    )
    found = await work_db.found_counts(db, user_id=user_id, runs=runs)
    items = []
    for run in runs:
        params = run.params or {}
        company_id = _uuid(params.get("company_id"))
        person_id = _uuid(params.get("person_id"))
        items.append(
            WorkItem(
                id=str(run.id),
                kind=KINDS[run.kind],
                status="running" if run.status == "pending" else run.status,
                about=_about(params, companies.get(company_id), people.get(person_id)),
                company_id=company_id if company_id in companies else None,
                person_id=person_id if person_id in people else None,
                found=found.get(run.id) if run.status == "completed" else None,
                task=_task(run),
                error=run.error if run.status == "failed" else None,
                started_at=run.started_at or run.created_at,
                finished_at=run.finished_at,
            )
        )
    return items


def _task(run: PipelineRun) -> Literal["competitors", "investors", "check"] | None:
    task = search_ask.stored(run.params).task if run.kind == founder_runs.KIND else "all"
    return None if task == "all" else task


def _about(params: dict[str, Any], domain: str | None, person: str | None) -> str | None:
    if person or domain:
        return person or company_name(domain or "")
    product = ((params.get("profile") or {}).get("product") or {}).get("name")
    return product or params.get("website")


async def _research_items(*, user_id: UUID, goal_id: UUID) -> list[WorkItem]:
    try:
        recent = await research_jobs.recent(get_arq_pool(), user_id=user_id, goal_id=goal_id)
    except Exception:  # noqa: BLE001 - the runs still show without it
        logger.warning("recent research not readable", exc_info=True)
        return []
    items = []
    for domain, state in recent:
        status = _RESEARCH_STATUS.get(state.get("status", ""))
        # Research started before the start time was kept has none to show.
        if status is None or not state.get("started_at"):
            continue
        ended = state.get("finished_at")
        items.append(
            WorkItem(
                id=f"research:{domain}",
                kind="company_research",
                status=status,
                about=company_name(domain),
                company_id=_uuid(state.get("company_id")),
                started_at=datetime.fromisoformat(state["started_at"]),
                finished_at=datetime.fromisoformat(ended) if ended else None,
            )
        )
    return items


def _ids(runs: list[PipelineRun], kind: str, key: str) -> list[UUID]:
    ids = (_uuid((run.params or {}).get(key)) for run in runs if run.kind == kind)
    return [i for i in ids if i]


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except ValueError:
        return None
