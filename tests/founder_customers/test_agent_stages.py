"""A founder run handed to inroad-agents runs as stages agents starts one at
a time: the customer search, naming a buyer, finding emails, then saving.
Each stage is the pipeline's own node on the result kept between stages."""

from __future__ import annotations

import httpx
import pytest

from app.core.errors import AppError
from app.goals import dispatch
from app.pipelines.founder_customers.db import founder_results as founder_results_db
from app.pipelines.founder_customers.schemas.founder import (
    Contact,
    ContactEmail,
    ContactPerson,
    Customer,
    FounderResultBody,
    Proof,
)
from app.pipelines.founder_customers.services import agent_stages
from app.pipelines.founder_customers.services.search_client import CustomerSearchClient
from app.pipelines.meet_people.models.meet_people import PersonSource
from tests.career_arc_builders import FakeRedis
from tests.founder_customers.test_runs import _start
from tests.helpers import make_user


def _customer(name: str, *, person: bool = False, email: bool = False) -> Customer:
    return Customer(
        kind="company",
        name=name,
        url=f"https://{name.lower()}.com",
        customer_type="clinics",
        why="fits",
        rank=1,
        proof=[],
        contact=Contact(
            route="email" if email else "none",
            person=ContactPerson(name="Ana", source_url="https://x", own_site=True)
            if person
            else None,
            email=ContactEmail(value="ana@x.com", status="verified") if email else None,
        ),
    )


@pytest.fixture
def redis(monkeypatch) -> FakeRedis:
    fake, dispatcher = FakeRedis(), FakeRedis()
    monkeypatch.setattr(agent_stages, "get_arq_pool", lambda: fake)
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: dispatcher)
    return fake


async def test_starting_a_stage_queues_it_once_and_an_unknown_stage_is_refused(redis, db_session):
    owner = await make_user(db_session, "stage-start@founder.test")
    goal, run = await _start(db_session, owner)

    await agent_stages.start(user_id=owner, run_id=run.id, stage="buyers")
    status = await agent_stages.status(run_id=run.id, stage="buyers")

    assert status["status"] == "queued"
    assert redis.enqueued[0][0] == "founder_agent_stage_job"
    with pytest.raises(AppError) as bad:
        await agent_stages.start(user_id=owner, run_id=run.id, stage="anything")
    assert bad.value.code == "unknown_founder_stage"


async def test_a_stage_runs_its_node_on_the_kept_result_and_counts_it(
    redis, db_session, monkeypatch
):
    owner = await make_user(db_session, "stage-run@founder.test")
    goal, run = await _start(db_session, owner)
    await agent_stages.keep(run.id, FounderResultBody(customers=[_customer("Acme")]))

    async def name_buyers(sourcing, result, profile):
        return result.model_copy(update={"customers": [_customer("Acme", person=True)]})

    monkeypatch.setattr(agent_stages.buyers, "add_buyers", name_buyers)

    async def token(*, audience: str, scope: str) -> str:
        return "token"

    monkeypatch.setattr(
        agent_stages.founder_search,
        "open_client",
        lambda: CustomerSearchClient(
            "http://sourcing.internal:8001/",
            token,
            http=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))),
        ),
    )

    await agent_stages.run_stage(db_session, user_id=owner, run_id=run.id, stage="buyers")

    status = await agent_stages.status(run_id=run.id, stage="buyers")
    assert status["status"] == "done"
    assert status["counts"] == {"customers": 1, "with_person": 1, "with_email": 0}


async def test_saving_stores_the_kept_result_as_the_runs_answer(redis, db_session):
    owner = await make_user(db_session, "stage-save@founder.test")
    goal, run = await _start(db_session, owner)
    await agent_stages.keep(
        run.id, FounderResultBody(customers=[_customer("Acme", person=True, email=True)])
    )

    counts = await agent_stages.save(db_session, user_id=owner, goal_id=goal.id, run_id=run.id)

    saved = await founder_results_db.get_founder_result(
        db_session, user_id=owner, pipeline_run_id=run.id
    )
    assert counts == {"customers": 1, "with_person": 1, "with_email": 1}
    assert saved is not None and saved["customers"][0]["name"] == "Acme"


async def test_with_agents_on_the_founder_job_hands_the_run_off(redis, db_session, monkeypatch):
    from app.db import pipeline_run as pipeline_run_db
    from app.jobs import pipeline_job
    from app.pipelines.founder_customers.jobs import find_customers as job_module
    from tests.founder_customers.test_runs import _patch_session_factory

    _patch_session_factory(monkeypatch, db_session)
    owner = await make_user(db_session, "stage-handoff@founder.test")
    goal, run = await _start(db_session, owner)
    handed: list[dict] = []

    async def hand_off(db, **kwargs):
        handed.append(kwargs)
        return pipeline_job.HANDED_OFF

    monkeypatch.setattr(job_module.agent_handoff, "enabled", lambda: True)
    monkeypatch.setattr(job_module.agent_handoff, "hand_off", hand_off)

    await job_module.find_customers_job({}, str(run.id), str(owner), str(goal.id))

    assert handed[0]["kind"] == "founder_customers" and handed[0]["journey"] == "founder"
    still = await pipeline_run_db.get_pipeline_run(db_session, user_id=owner, run_id=run.id)
    assert still.status == "running"


async def test_saving_adds_customers_with_a_buyer_email_to_the_goal_to_write_to(
    redis, db_session, monkeypatch
):
    from app.db import companies as companies_db
    from app.services import companies as companies_service

    owner = await make_user(db_session, "stage-people@founder.test")
    goal, run = await _start(db_session, owner)
    known = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        goal_id=goal.id,
        dossier=agent_stages.CompanyDossier(domain="known.com"),
    )
    proven = _customer("Acme", person=True, email=True).model_copy(
        update={
            "proof": [Proof(quote="Acme is hiring Docker engineers.", url="https://acme.com/jobs")]
        }
    )
    await agent_stages.keep(
        run.id,
        FounderResultBody(
            customers=[
                proven,
                _customer("Beta", person=True),
                _customer("Known", person=True, email=True),
            ]
        ),
    )

    await agent_stages.save(db_session, user_id=owner, goal_id=goal.id, run_id=run.id)

    domains = await companies_db.list_domains(db_session, user_id=owner, goal_id=goal.id)
    assert domains == {"acme.com", "known.com"}
    from sqlalchemy import select

    from app.models.company import Company
    from app.models.person import Person

    email = await db_session.scalar(
        select(Person.email)
        .join(Company, Company.primary_contact_id == Person.id)
        .where(Company.user_id == owner, Company.domain == "acme.com")
    )
    assert email == "ana@x.com"
    # What showed they fit, kept where the writer reads facts.
    quote = await db_session.scalar(
        select(PersonSource.quote).join(Person, Person.id == PersonSource.person_id)
    )
    assert quote == "Acme is hiring Docker engineers."
    assert known.primary_contact_id is None  # a company already on the goal is left as it was


def test_the_worker_runs_the_stage_job():
    from app.journeys.loader import worker_functions

    assert agent_stages.JOB in {f.__name__ for f in worker_functions()}
