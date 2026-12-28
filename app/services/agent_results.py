"""The latest results of one goal, whatever its journey, for inroad-agents to
read back: founder customers, people found to meet, or the goal's companies.
Never an email address."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import companies as companies_db
from app.db import pipeline_run as pipeline_run_db
from app.goals import service as goals_service
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_deals as deals_db
from app.pipelines.founder_customers.services import founder_runs, outreach_contacts
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.services import runs as meet_runs
from app.schemas.agents import GoalResults, ResultItem
from app.schemas.company import CompanySort
from app.utils.domain import homepage_url

_LIMIT = 20
# The run whose progress a journey's results report.
_RUN_KINDS = {
    "job_seeker": "company_match",
    "founder": founder_runs.KIND,
    "meet_people": meet_runs.KIND,
}


async def results(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> GoalResults:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    kind = _RUN_KINDS.get(goal.journey)
    run = (
        await pipeline_run_db.get_latest_run(db, user_id=user_id, goal_id=goal_id, kind=kind)
        if kind
        else None
    )
    if goal.journey == "founder":
        items = await _customers(db, user_id=user_id, goal_id=goal_id, run=run)
        # A founder goal holds no companies of its own: these are ones agents found.
        items += await _companies(db, user_id=user_id, goal_id=goal_id)
    elif goal.journey == "meet_people":
        items = await _people(db, user_id=user_id, run=run)
    else:
        items = await _companies(db, user_id=user_id, goal_id=goal_id)
        if goal.journey == "general":
            # People first: they are who the person can write to.
            items = await _found_people(db, user_id=user_id, goal_id=goal_id) + items
    return GoalResults(
        status=run.status if run else "none", run_id=run.id if run else None, items=items
    )


async def _customers(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run: PipelineRun | None
) -> list[ResultItem]:
    if run is None:
        return []
    found = await founder_runs.read_run(db, user_id=user_id, run=run)
    written = await _written(db, user_id=user_id, goal_id=goal_id, product_id=run.subject)
    items = []
    for c in [c for c in found.customers if not c.checking][:_LIMIT]:
        person, email = c.contact.person, c.contact.email
        status, subject = written.get(outreach_contacts.customer_key(c), (None, None))
        items.append(
            ResultItem(
                name=c.name,
                detail=_customer_type(run, c.customer_type),
                url=c.url,
                why=c.why,
                person=person.name if person else None,
                person_title=person.title if person else None,
                has_email=bool(email and email.value),
                email_status=status,
                email_subject=subject,
            )
        )
    return items


async def _written(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: str | None
) -> dict[str, tuple[str, str | None]]:
    """By customer: where the email or deal stands, and the first email's subject."""
    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id)
    rows = [row for row in rows if str(row[0].product_id) == product_id]
    drafts = await contacts_db.drafts_by_person(
        db, user_id=user_id, goal_id=goal_id, person_ids=[person.id for _, person, _ in rows]
    )
    calls = {
        person_id: (meeting, deal)
        for person_id, meeting, deal in await deals_db.calls(db, user_id=user_id, goal_id=goal_id)
    }
    result = {}
    for contact, person, _ in rows:
        mine = drafts.get(person.id, [])
        meeting, deal = calls.get(person.id, (None, None))
        if deal:
            status = f"deal {deal.result}"
        elif meeting:
            status = "call planned"
        elif person.stage == "replied":
            status = "they answered"
        elif any(d.sent_at for d in mine):
            status = "sent, no answer yet"
        elif mine:
            status = "written, waiting for the founder to send"
        else:
            status = "not written yet"
        result[contact.customer_key] = (status, mine[0].subject if mine else None)
    return result


def _customer_type(run: PipelineRun, type_id: str) -> str:
    """The name of the customer type, from the run's own copy of the product."""
    types = (run.params or {}).get("profile", {}).get("customer_types", [])
    return next((t.get("name", type_id) for t in types if t.get("id") == type_id), type_id)


async def _people(db: AsyncSession, *, user_id: UUID, run: PipelineRun | None) -> list[ResultItem]:
    if run is None:
        return []
    found = await meet_runs.read_run(db, user_id=user_id, run=run)
    return [
        ResultItem(
            name=p.name,
            detail=p.org,
            url=p.sources[0].url if p.sources else None,
            why=p.why,
            fit=p.fit,
            stage=p.stage,
            person=p.name,
            person_title=p.title,
            has_email=bool(p.email),
        )
        for p in found.people[:_LIMIT]
    ]


async def _found_people(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[ResultItem]:
    found = await meet_db.goal_people(db, user_id=user_id, goal_id=goal_id)
    return [
        ResultItem(
            name=person.name,
            detail=person.org_name,
            url=sources[0].url if sources else None,
            why=person.why,
            fit=person.fit_score,
            stage=person.stage,
            person=person.name,
            person_title=person.title,
            person_id=person.id,
            has_email=bool(person.email),
        )
        for person, sources in found[:_LIMIT]
    ]


async def _companies(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[ResultItem]:
    rows, _ = await companies_db.list_companies(
        db,
        user_id=user_id,
        search=None,
        stage=None,
        sort=CompanySort.updated_desc,
        page=1,
        page_size=_LIMIT,
        goal_id=goal_id,
    )
    return [
        ResultItem(
            name=c.homepage_title or c.domain,
            detail=c.matched_role_title,
            url=homepage_url(c.domain),
            why="; ".join(c.fit_reasons or []) or None,
            fit=c.fit_score,
            stage=c.stage,
        )
        # Companies a research session read on the web come before keyword matches from our data.
        for c in sorted(rows, key=lambda c: c.match_source != "agent_web")
    ]
