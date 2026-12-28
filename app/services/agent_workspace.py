"""One goal's workspace for Ask: what the person has there, with the ids their changes
name. Never an email address, and nothing of another goal but what is the person's own."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import companies as companies_db
from app.db import people as people_db
from app.db import pipeline_run as pipeline_run_db
from app.goals import service as goals_service
from app.journeys.job_seeker.service import JOURNEY as JOB_SEEKER
from app.pipelines.founder_customers.services import founder_runs
from app.schemas.agent_workspace import (
    WorkspaceBlocked,
    WorkspaceCompany,
    WorkspaceCustomer,
    WorkspaceDraft,
    WorkspaceOut,
    WorkspacePerson,
    WorkspaceScheduled,
    WorkspaceToday,
)
from app.schemas.company import CompanySort
from app.services import companies as companies_service
from app.services import outreach as outreach_service
from app.services import outreach_queue, send_guard
from app.services import today as today_service

_LIMIT = 40
_SHORT = 20


async def read(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, search: str | None = None
) -> WorkspaceOut:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    companies = await companies_service.list_companies(
        db,
        user_id=user_id,
        goal_id=goal_id,
        search=search,
        stage=None,
        sort=CompanySort.updated_desc,
        page=1,
        page_size=_LIMIT,
    )
    people, people_total = await people_db.search_people(
        db, user_id=user_id, goal_id=goal_id, search=search, limit=_LIMIT
    )
    drafts = await outreach_service.waiting_for_review(db, user_id=user_id, goal_id=goal_id)
    scheduled = await outreach_queue.list_scheduled(db, user_id=user_id)
    blocked = await send_guard.list_blocked(db, user_id=user_id)
    return WorkspaceOut(
        companies=[
            WorkspaceCompany(
                id=c.id,
                name=c.homepage_title or c.domain,
                domain=c.domain,
                stage=c.stage,
                role=c.matched_role_title,
                fit=c.fit_score,
                notes=c.notes,
            )
            for c in companies.items
        ],
        companies_total=companies.total,
        companies_by_stage=await companies_db.count_by_stage(db, user_id=user_id, goal_id=goal_id),
        people_by_stage=await people_db.count_by_stage(db, user_id=user_id, goal_id=goal_id),
        people=[
            WorkspacePerson(
                id=person.id,
                name=person.name,
                title=person.title,
                org=domain or person.org_name,
                stage=person.stage,
                outcome=person.outcome,
                has_email=bool(person.email),
                not_now=person.not_now_since is not None,
            )
            for person, domain in people
        ],
        people_total=people_total,
        customers=(
            await _customers(db, user_id=user_id, goal_id=goal_id, search=search)
            if goal.journey == "founder"
            else []
        ),
        today=(
            await _today(db, user_id=user_id, goal_id=goal_id) if goal.journey == JOB_SEEKER else []
        ),
        drafts=[
            WorkspaceDraft(
                person_id=d.person_id,
                person_name=d.person_name,
                company=d.company_name or d.company_domain,
                sequence_index=d.sequence_index,
                subject=d.subject,
                body=d.body,
            )
            for d in drafts[:_SHORT]
        ],
        scheduled=[
            WorkspaceScheduled(
                id=s.id,
                person_id=s.person_id,
                person_name=s.person_name,
                company=s.company_name,
                subject=s.subject,
                send_at=s.send_at,
            )
            for s in scheduled.items[:_SHORT]
        ],
        do_not_contact=[
            WorkspaceBlocked(kind=b.kind, value=_masked(b.value)) for b in blocked[:_LIMIT]
        ],
    )


async def viewing(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, record_id: UUID
) -> dict[str, str] | None:
    """The company or person whose page is open; None for anything not on this goal."""
    who = {"user_id": user_id, "goal_id": goal_id}
    if company := await companies_db.get_company(db, **who, company_id=record_id):
        kind, name = "company", company.homepage_title or company.domain
    elif person := await people_db.get_person(db, **who, person_id=record_id):
        kind, name = "person", person.name
    else:
        return None
    return {"kind": kind, "id": str(record_id), "name": name[:200]}


def _masked(value: str) -> str:
    local, at, domain = value.partition("@")
    return f"{local[:1]}***@{domain}" if at else value


async def _today(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[WorkspaceToday]:
    queue = await today_service.queue(db, user_id=user_id, goal_id=goal_id)
    return [
        WorkspaceToday(
            kind=i.kind,
            company_id=i.company_id,
            name=i.homepage_title or i.domain,
            reason=i.reason,
        )
        for i in queue.items
    ]


async def _customers(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, search: str | None
) -> list[WorkspaceCustomer]:
    """Those of the goal's latest customer search, as the founder's list shows them."""
    run = await pipeline_run_db.get_latest_run(
        db, user_id=user_id, goal_id=goal_id, kind=founder_runs.KIND
    )
    if run is None or not run.subject:
        return []
    found = await founder_runs.read_run(db, user_id=user_id, run=run)
    wanted = (search or "").casefold()
    return [
        WorkspaceCustomer(product_id=UUID(run.subject), name=c.name, why=c.why)
        for c in found.customers
        if wanted in c.name.casefold()
    ][:_LIMIT]
