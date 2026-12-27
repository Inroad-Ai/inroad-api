"""A founder run handed to inroad-agents, as stages agents starts one at a
time and follows: the customer search, a buyer at the best customers, their
emails, then saving the result. Each stage is the pipeline's own node, run as
a job on the result kept in Redis between stages; the founder's enrichment
keys never leave this service."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.core.rate_limit_policies import FOUNDER_RUN_PER_USER
from app.db import companies as companies_db
from app.db import people as people_db
from app.db import pipeline_run as pipeline_run_db
from app.goals import service as goals_service
from app.jobs.pipeline_job import failure_of
from app.journeys.founder import service as founder_service
from app.journeys.founder.schemas import FounderIntent
from app.models.pipeline_run import PipelineRun
from app.outreach_evidence import db as evidence_db
from app.pipelines.founder_customers.core.errors import FounderProductIncomplete
from app.pipelines.founder_customers.graph.find_buyers import find_buyers
from app.pipelines.founder_customers.graph.find_emails import find_emails
from app.pipelines.founder_customers.graph.send_search_brief import send_search_brief
from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.graph.wait_for_search import wait_for_search
from app.pipelines.founder_customers.schemas.founder import FounderResultBody
from app.pipelines.founder_customers.services import (
    buyers,  # noqa: F401 - patched in tests through this module
    founder_progress,
    founder_runs,
    founder_search,
)
from app.schemas.dossier import CompanyDossier, EmailStatus, PeopleResult, PersonRole
from app.schemas.dossier import Person as DossierPerson
from app.services import agent_runs
from app.services import companies as companies_service
from app.utils.domain import normalize_domain

logger = logging.getLogger(__name__)

AGENTS = agent_runs.AGENTS
STAGES = ("search", "buyers", "emails")
JOB = "founder_agent_stage_job"
# Longer than the run's own time limit; read only while the run goes.
_TTL_SECONDS = 6 * 60 * 60
_MAX_QUOTES = 3
_UNKNOWN_STAGE = AppError("unknown_founder_stage", "No such founder stage.", status_code=422)
SEARCH_IN_PROGRESS = AppError(
    "match_in_progress", "A search for this goal is already running.", status_code=409
)
_NOT_FOUNDER = AppError("not_a_founder_goal", "This is not a founder goal.", status_code=422)
_NOT_ACTIVE = AppError("goal_not_active", "Resume this goal before running it.", status_code=422)
_NOTHING_KEPT = AppError(
    "founder_result_missing", "Run the customer search stage first.", status_code=409
)


def _result_key(run_id: UUID) -> str:
    return f"inroad:founder-agent:{run_id}:result"


def _status_key(run_id: UUID, stage: str) -> str:
    return f"inroad:founder-agent:{run_id}:{stage}"


def counts(result: FounderResultBody) -> dict[str, int]:
    return {
        "customers": len(result.customers),
        "with_person": sum(c.contact.person is not None for c in result.customers),
        "with_email": sum(
            bool(c.contact.email and c.contact.email.value) for c in result.customers
        ),
    }


async def keep(run_id: UUID, result: FounderResultBody) -> None:
    await get_arq_pool().set(_result_key(run_id), result.model_dump_json(), ex=_TTL_SECONDS)


async def kept(run_id: UUID) -> FounderResultBody | None:
    raw = await get_arq_pool().get(_result_key(run_id))
    if not raw:
        return None
    return FounderResultBody.model_validate_json(raw)


async def _set_status(run_id: UUID, stage: str, **fields: Any) -> None:
    await get_arq_pool().set(_status_key(run_id, stage), json.dumps(fields), ex=_TTL_SECONDS)


async def open_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> PipelineRun:
    """A customer search agents runs itself for the goal's product, already handed off."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != "founder":
        raise _NOT_FOUNDER
    if goal.status != "active":
        raise _NOT_ACTIVE
    product = await founder_service.brief_product(db, user_id=user_id, goal_id=goal_id)
    intent = FounderIntent.model_validate(product.intent if product else {})
    if product is None or intent.missing():
        raise FounderProductIncomplete(intent.missing())
    subject = str(product.id)
    active = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=goal_id, kind=founder_runs.KIND, subject=subject
    )
    if active is not None:
        if active.handed_off_to == AGENTS and active.status == "running":
            return active
        raise SEARCH_IN_PROGRESS
    return await agent_runs.open_handed_off(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind=founder_runs.KIND,
        quota=FOUNDER_RUN_PER_USER,
        params={"profile": intent.to_profile().model_dump(mode="json")},
        subject=subject,
    )


async def start(*, user_id: UUID, run_id: UUID, stage: str) -> None:
    if stage not in STAGES:
        raise _UNKNOWN_STAGE
    await _set_status(run_id, stage, status="queued")
    await get_arq_pool().enqueue_job(
        JOB, str(run_id), str(user_id), stage, _job_id=f"founder-stage:{run_id}:{stage}"
    )


async def status(*, run_id: UUID, stage: str) -> dict[str, Any]:
    if stage not in STAGES:
        raise _UNKNOWN_STAGE
    raw = await get_arq_pool().get(_status_key(run_id, stage))
    found: dict[str, Any] = json.loads(raw) if raw else {"status": "not_started"}
    if stage == "search":
        found["progress"] = await founder_progress.load(run_id)
    return found


async def run_stage(db: AsyncSession, *, user_id: UUID, run_id: UUID, stage: str) -> None:
    """The stage's node on the kept result. A failure is recorded for agents
    to read; it decides whether the run can still finish without it."""
    await _set_status(run_id, stage, status="running")
    sourcing = founder_search.open_client()
    try:
        state = FounderCustomersState(
            db=db,
            sourcing=sourcing,
            pipeline_run_id=run_id,
            user_id=user_id,
            profile=await founder_runs.load_profile(db, user_id=user_id, run_id=run_id),
        )
        if stage == "search":
            state = state.model_copy(update=await send_search_brief(state))
            state = state.model_copy(update=await wait_for_search(state))
        else:
            current = await kept(run_id)
            if current is None:
                raise _NOTHING_KEPT
            state = state.model_copy(update={"result": current})
            node = find_buyers if stage == "buyers" else find_emails
            state = state.model_copy(update=await node(state))
        assert state.result is not None
        await keep(run_id, state.result)
        await _set_status(run_id, stage, status="done", counts=counts(state.result))
    except Exception as exc:
        logger.warning("founder agent stage %s failed: %s", stage, type(exc).__name__)
        code, message = failure_of(exc)
        await _set_status(run_id, stage, status="failed", error=code, message=message)
    finally:
        await sourcing.aclose()


async def save(db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID) -> dict[str, int]:
    """The result where the Customers screen reads it, and each customer whose
    buyer has an email as a company with that contact on the goal, so it can
    be drafted, reviewed and sent like any other."""
    result = await kept(run_id)
    if result is None:
        raise _NOTHING_KEPT
    await founder_runs.save_result(db, user_id=user_id, run_id=run_id, result=result)
    await db.commit()
    await _add_contacts(db, user_id=user_id, goal_id=goal_id, result=result)
    return counts(result)


async def _add_contacts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, result: FounderResultBody
) -> None:
    # A company already on the goal keeps its own research; a thin record would bury it.
    have = await companies_db.list_domains(db, user_id=user_id, goal_id=goal_id)
    for customer in result.customers:
        person, email = customer.contact.person, customer.contact.email
        if not (customer.url and person and email and email.value) or email.shared_inbox:
            continue
        if email.status not in ("verified", "risky"):
            continue
        domain = normalize_domain(customer.url)
        if not domain or domain in have:
            continue
        dossier = CompanyDossier(
            domain=domain,
            people=PeopleResult(
                people=[
                    DossierPerson(
                        name=person.name,
                        role_category=PersonRole.executive,
                        title=person.title,
                        email=email.value,
                        source="company-site",
                        email_status=(
                            EmailStatus.verified
                            if email.status == "verified"
                            else EmailStatus.unverified
                        ),
                    )
                ]
            ),
        )
        company = await companies_service.save_research_result(
            db, user_id=user_id, goal_id=goal_id, dossier=dossier
        )
        # The pipeline already chose the buyer; the job-seeker contact picker has no role to go on.
        rows = await people_db.list_people_for_company(
            db, user_id=user_id, company_id=company.id, goal_id=goal_id
        )
        buyer = next((r.id for r in rows if r.name.lower() == person.name.lower()), None)
        if buyer is not None:
            await people_db.set_contact_picks(
                db,
                user_id=user_id,
                company_id=company.id,
                picks=[(buyer, f"The buyer for {customer.customer_type}")],
                fallback=False,
                goal_id=goal_id,
            )
            await companies_db.update_company(
                db,
                user_id=user_id,
                company_id=company.id,
                values={"primary_contact_id": buyer},
                goal_id=goal_id,
            )
            await evidence_db.add_company_quotes(
                db,
                user_id=user_id,
                person_id=buyer,
                quotes=[(p.quote, p.url) for p in customer.proof[:_MAX_QUOTES]],
            )
        have.add(domain)
    await db.commit()
