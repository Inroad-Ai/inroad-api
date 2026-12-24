"""The founder goal's product checks, starting a search, the job that picks it
up, and reading the run back: against the real test database, with the queue
replaced by a fake."""

from __future__ import annotations

import copy
import json
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.errors import AppError
from app.core.security import create_access_token
from app.db import pipeline_run as pipeline_run_db
from app.goals import dispatch
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate
from app.jobs import pipeline_job
from app.journeys.founder import service as founder_service
from app.journeys.founder.schemas import FounderProductIn
from app.main import app
from app.pipelines.founder_customers.core.errors import (
    FounderProductIncomplete,
    FounderSearchFailed,
)
from app.pipelines.founder_customers.jobs import find_customers as job_module
from app.pipelines.founder_customers.schemas.founder import FounderProfile
from app.pipelines.founder_customers.services import founder_search
from app.pipelines.founder_customers.services.search_client import CustomerSearchClient
from tests.career_arc_builders import FakeRedis
from tests.goal_helpers import goal_for
from tests.helpers import make_user

PROFILE = {
    "product": {
        "name": "LabSprint",
        "website": None,
        "one_liner": "Short lessons plus hands-on labs in the browser.",
        "description": "A microlearning web app. Every lesson ends with a Docker lab.",
        "category": "Microlearning platform with hands-on tech labs",
        "features": ["Short lessons", "Browser labs"],
        "works_with": ["Docker"],
        "price": "$20 per learner per month",
        "kind": "software",
    },
    "customer_types": [
        {
            "id": "moving-to-containers",
            "kind": "company",
            "name": "Teams moving to containers",
            "description": "Companies adopting Docker whose teams need to learn it.",
            "signals": ["Job posts asking for Docker"],
            "buyer_titles": ["Head of Platform"],
        },
        {
            "id": "devops-communities",
            "kind": "community",
            "name": "DevOps communities",
            "description": "Groups where people learn Docker.",
            "signals": ["Active Docker meetup"],
            "buyer_titles": ["Organizer"],
        },
    ],
    "where": {"scope": "worldwide", "countries": [], "cities": []},
    "exclude": {"companies": [], "kinds": ["giants", "competitors"]},
}


def profile(**changes) -> dict:
    value = copy.deepcopy(PROFILE)
    value.update(changes)
    return value


@pytest.fixture
def queue(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: fake)
    return fake


def _patch_session_factory(monkeypatch, db_session) -> None:
    @asynccontextmanager
    async def fake_factory():
        yield db_session

    monkeypatch.setattr(pipeline_job, "async_session_factory", fake_factory)


async def _goal(db_session, user_id, intent=None, title="Find customers"):
    return await goals_service.create_goal(
        db_session,
        user_id=user_id,
        body=GoalCreate(
            journey="founder", title=title, intent=PROFILE if intent is None else intent
        ),
    )


async def _first_product(db_session, user_id, goal):
    listed = await founder_service.list_products(db_session, user_id=user_id, goal_id=goal.id)
    return listed.items[0]


async def _search(db_session, user_id, goal, product_id):
    return await founder_service.start_run(
        db_session, user_id=user_id, goal_id=goal.id, product_id=product_id
    )


async def _start(db_session, user_id):
    """A goal with the full product, and its search."""
    goal = await _goal(db_session, user_id)
    product = await _first_product(db_session, user_id, goal)
    return goal, await _search(db_session, user_id, goal, product.id)


async def _read(db_session, user_id, goal, run):
    return await founder_service.get_run(
        db_session, user_id=user_id, goal_id=goal.id, product_id=UUID(run.subject), run_id=run.id
    )


async def _save(db_session, user_id, goal, product_id, intent):
    return await founder_service.update_product(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=product_id,
        body=FounderProductIn(intent=intent),
    )


def test_a_full_profile_is_accepted():
    assert FounderProfile.model_validate(PROFILE).product.name == "LabSprint"


@pytest.mark.parametrize(
    "bad",
    [
        profile(customer_types=[]),
        profile(where={"scope": "countries", "countries": [], "cities": []}),
        profile(where={"scope": "cities", "countries": [], "cities": ["London"]}),
        profile(where={"scope": "countries", "countries": ["uk"], "cities": []}),
        profile(customer_types=[PROFILE["customer_types"][0]] * 2),
        profile(competitors=["Udemy"]),
    ],
    ids=["no-types", "countries-empty", "city-without-country", "bad-code", "same-id", "extra"],
)
def test_an_incomplete_or_wrong_profile_is_refused(bad):
    with pytest.raises(ValidationError):
        FounderProfile.model_validate(bad)


def test_a_customer_kind_outside_the_four_is_refused():
    value = copy.deepcopy(PROFILE)
    value["customer_types"][0]["kind"] = "investor"

    with pytest.raises(ValidationError):
        FounderProfile.model_validate(value)


async def test_starting_copies_the_product_and_queues_the_search(db_session, queue):
    user_id = await make_user(db_session, "founder-start@example.com")

    goal, run = await _start(db_session, user_id)

    assert (run.kind, run.status, run.goal_id) == ("founder_customers", "pending", goal.id)
    assert run.subject == str((await _first_product(db_session, user_id, goal)).id)
    assert run.params["profile"]["product"]["name"] == "LabSprint"
    assert queue.enqueued == [("find_customers_job", (str(run.id), str(user_id), str(goal.id)))]


async def test_a_goal_can_be_made_before_its_product_but_not_searched(db_session, queue):
    user_id = await make_user(db_session, "founder-early@example.com")
    goal = await _goal(db_session, user_id, {"product": PROFILE["product"]})
    product = await _first_product(db_session, user_id, goal)

    with pytest.raises(FounderProductIncomplete) as exc_info:
        await _search(db_session, user_id, goal, product.id)
    assert exc_info.value.details == {"missing": ["customer_types", "where"]}
    assert queue.enqueued == []

    await _save(db_session, user_id, goal, product.id, PROFILE)
    run = await _search(db_session, user_id, goal, product.id)
    assert run.status == "pending"


@pytest.mark.parametrize(
    "bad",
    [{"competitors": ["Udemy"]}, {"customer_types": [PROFILE["customer_types"][0]] * 2}],
    ids=["unknown-field", "same-id"],
)
async def test_a_goal_refuses_wrong_product_details(db_session, bad):
    user_id = await make_user(db_session, "founder-bad@example.com")

    with pytest.raises(AppError) as exc_info:
        await _goal(db_session, user_id, bad)
    assert exc_info.value.code == "invalid_intent"


async def test_a_second_start_returns_the_search_in_flight(db_session, queue):
    user_id = await make_user(db_session, "founder-busy@example.com")
    goal, run = await _start(db_session, user_id)
    product_id = UUID(run.subject)
    await _save(
        db_session,
        user_id,
        goal,
        product_id,
        profile(product={**PROFILE["product"], "name": "Renamed"}),
    )

    again = await _search(db_session, user_id, goal, product_id)

    assert again.id == run.id and len(queue.enqueued) == 1
    # The run still shows the product it was started for.
    assert (await _read(db_session, user_id, goal, run)).product.name == "LabSprint"


async def test_onboarding_product_becomes_the_goals_first_product(db_session):
    user_id = await make_user(db_session, "founder-adopt@example.com")
    goal = await _goal(db_session, user_id)

    listed = await founder_service.list_products(db_session, user_id=user_id, goal_id=goal.id)
    again = await founder_service.list_products(db_session, user_id=user_id, goal_id=goal.id)

    assert [p.intent.product.name for p in listed.items] == ["LabSprint"]
    assert [p.id for p in again.items] == [listed.items[0].id]
    stored = await goals_service.get_goal(db_session, user_id=user_id, goal_id=goal.id)
    assert stored.intent == {}


async def test_two_products_of_one_founder_keep_their_searches_apart(db_session, queue):
    user_id = await make_user(db_session, "founder-two@example.com")
    goal, run = await _start(db_session, user_id)
    second = await founder_service.create_product(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        body=FounderProductIn(intent=profile(product={**PROFILE["product"], "name": "Second"})),
    )

    with pytest.raises(AppError) as exc_info:
        await founder_service.get_run(
            db_session, user_id=user_id, goal_id=goal.id, product_id=second.id, run_id=run.id
        )
    assert exc_info.value.code == "founder_product_not_found"

    other = await _search(db_session, user_id, goal, second.id)
    latest = await founder_service.get_latest_run(
        db_session, user_id=user_id, goal_id=goal.id, product_id=UUID(run.subject)
    )
    assert other.id != run.id and latest.run_id == run.id
    assert len(queue.enqueued) == 2


async def test_a_founder_cannot_add_more_than_the_limit(db_session, monkeypatch):
    monkeypatch.setattr(founder_service, "MAX_PRODUCTS", 2)
    user_id = await make_user(db_session, "founder-limit@example.com")
    goal = await _goal(db_session, user_id)
    body = FounderProductIn(intent={"product": PROFILE["product"]})
    await founder_service.create_product(db_session, user_id=user_id, goal_id=goal.id, body=body)

    with pytest.raises(AppError) as exc_info:
        await founder_service.create_product(
            db_session, user_id=user_id, goal_id=goal.id, body=body
        )
    assert exc_info.value.code == "founder_product_limit"


async def test_a_deleted_product_is_gone(db_session):
    user_id = await make_user(db_session, "founder-delete@example.com")
    goal = await _goal(db_session, user_id)
    product = await _first_product(db_session, user_id, goal)

    await founder_service.delete_product(
        db_session, user_id=user_id, goal_id=goal.id, product_id=product.id
    )

    listed = await founder_service.list_products(db_session, user_id=user_id, goal_id=goal.id)
    assert listed.items == []


async def test_a_pending_run_reads_back_with_empty_lists(db_session, queue):
    user_id = await make_user(db_session, "founder-read@example.com")
    goal, run = await _start(db_session, user_id)

    result = await _read(db_session, user_id, goal, run)

    assert result.status == "pending" and result.product.name == "LabSprint"
    assert result.competitors == [] and result.customers == [] and result.notes == []
    assert result.investors == []


async def test_another_users_goal_is_not_found(db_session, queue):
    owner = await make_user(db_session, "founder-owner@example.com")
    other = await make_user(db_session, "founder-other@example.com")
    goal, run = await _start(db_session, owner)

    for call in (
        _read(db_session, other, goal, run),
        _search(db_session, other, goal, UUID(run.subject)),
        founder_service.list_products(db_session, user_id=other, goal_id=goal.id),
    ):
        with pytest.raises(AppError) as exc_info:
            await call
        assert exc_info.value.code == "goal_not_found"


async def test_a_job_search_goal_has_no_customer_search(db_session, queue):
    user_id = await make_user(db_session, "founder-job-goal@example.com")
    goal = await goal_for(db_session, user_id)

    with pytest.raises(AppError) as exc_info:
        await _search(db_session, user_id, goal, uuid4())
    assert exc_info.value.code == "goal_not_found" and queue.enqueued == []


def _search_body(request_id: str, status: str = "completed", **extra) -> dict:
    return {
        "id": SEARCH_ID,
        "request_id": request_id,
        "status": status,
        "created_at": "2026-12-11T10:00:00Z",
        "started_at": "2026-12-11T10:00:00Z",
        "completed_at": "2026-12-11T10:00:42Z" if status != "pending" else None,
        "error": None,
        "competitors": [],
        "customers": [],
        "candidates_seen": 0,
        "removed": {},
        "usage": None,
        "notes": [],
        "timings": [],
        **extra,
    }


SEARCH_ID = "6c1a6b52-0c8a-4f0e-9a49-3b7d3f0f2b11"
PROOF = {"quote": "Hands-on DevOps labs", "url": "https://kodekloud.com/"}
FOUND = {
    "competitors": [
        {
            "name": "KodeKloud",
            "website": "https://kodekloud.com/",
            "about": "DevOps courses with hands-on labs in the browser.",
        }
    ],
    "investors": [
        {
            "name": "Northwind Ventures",
            "backs": [
                {
                    "competitor": "KodeKloud",
                    "round": "Series A",
                    "source": "news",
                    "url": "https://news.example/kodekloud-a",
                    "quote": "Series A led by Northwind Ventures",
                }
            ],
        }
    ],
    "customers": [
        {
            "kind": "community",
            "name": "Docker Lahore",
            "url": "https://meetup.com/docker-lahore",
            "customer_type": "devops-communities",
            "why": "Monthly Docker meetups",
            "rank": 1,
            "proof": [PROOF],
            "contact": {"route": "join_link", "link": "https://meetup.com/docker-lahore"},
            "a_field_sourcing_added_later": True,
        }
    ],
    "candidates_seen": 12,
    "removed": {"competitors": 2, "giants": 1},
    "usage": {"olostep_credits": 4, "llm_calls": 2},
}


class FakeSourcing:
    """Answers sourcing's customer-search contract; records what was sent."""

    def __init__(self, *answers: dict) -> None:
        self.answers = list(answers)
        self.sent: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            self.sent.append(json.loads(request.content))
        body = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return httpx.Response(202 if request.method == "POST" else 200, json=body)


def _use_sourcing(monkeypatch, fake: FakeSourcing) -> None:
    async def no_sleep(seconds: float) -> None:
        return None

    async def token(*, audience: str, scope: str) -> str:
        return "token"

    def open_client() -> CustomerSearchClient:
        return CustomerSearchClient(
            "http://sourcing.internal:8001/",
            token,
            http=httpx.AsyncClient(transport=httpx.MockTransport(fake)),
            sleep=no_sleep,
        )

    monkeypatch.setattr(founder_search, "open_client", open_client)


async def test_the_job_sends_the_brief_and_saves_what_sourcing_found(
    db_session, queue, monkeypatch
):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "founder-job@example.com")
    goal, run = await _start(db_session, user_id)
    fake = FakeSourcing(_search_body(str(run.id), "pending"), _search_body(str(run.id), **FOUND))
    _use_sourcing(monkeypatch, fake)

    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    result = await _read(db_session, user_id, goal, run)
    assert result.status == "completed"
    assert [c.name for c in result.competitors] == ["KodeKloud"]
    [investor] = result.investors
    assert investor.name == "Northwind Ventures"
    assert investor.backs[0].competitor == "KodeKloud" and investor.backs[0].source == "news"
    assert result.customers[0].contact.route == "join_link"
    assert result.stats.candidates == 12 and result.stats.removed.giants == 1
    assert result.stats.seconds == 42 and result.stats.llm_calls == 2
    [sent] = fake.sent
    assert sent["request_id"] == str(run.id)
    assert "user_id" not in json.dumps(sent) and "founder-job" not in json.dumps(sent)


async def test_a_second_search_skips_what_the_first_found_and_both_read_as_one_list(
    db_session, queue, monkeypatch
):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "founder-again@example.com")
    goal, first = await _start(db_session, user_id)
    _use_sourcing(monkeypatch, FakeSourcing(_search_body(str(first.id), **FOUND)))
    await job_module.find_customers_job({}, str(first.id), str(user_id), str(goal.id))
    second = await _search(db_session, user_id, goal, UUID(first.subject))
    assert second.id != first.id

    newer = copy.deepcopy(FOUND)
    newer["customers"][0].update(
        name="Kubernetes Karachi", url="https://meetup.com/k8s-karachi", rank=1
    )
    fake = FakeSourcing(_search_body(str(second.id), **newer))
    _use_sourcing(monkeypatch, fake)
    await job_module.find_customers_job({}, str(second.id), str(user_id), str(goal.id))

    [sent] = fake.sent
    assert sent["already_found"] == {"websites": [], "names": ["Docker Lahore"]}
    result = await _read(db_session, user_id, goal, second)
    assert [(c.name, c.rank, c.found_in) for c in result.customers] == [
        ("Kubernetes Karachi", 1, [second.id]),
        ("Docker Lahore", 2, [first.id]),
    ]
    assert [s.run_id for s in result.searches] == [second.id, first.id]
    [kodekloud] = result.competitors
    assert kodekloud.found_in == [second.id, first.id]
    # The first search, read on its own, still shows only what it had then.
    earlier = await _read(db_session, user_id, goal, first)
    assert [c.name for c in earlier.customers] == ["Docker Lahore"]


async def test_a_search_in_flight_still_shows_the_customers_found_before(
    db_session, queue, monkeypatch
):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "founder-waiting@example.com")
    goal, first = await _start(db_session, user_id)
    _use_sourcing(monkeypatch, FakeSourcing(_search_body(str(first.id), **FOUND)))
    await job_module.find_customers_job({}, str(first.id), str(user_id), str(goal.id))

    second = await _search(db_session, user_id, goal, UUID(first.subject))
    result = await _read(db_session, user_id, goal, second)

    assert result.status == "pending"
    assert [c.name for c in result.customers] == ["Docker Lahore"]


async def test_a_failed_search_fails_the_run_with_sourcings_message(db_session, queue, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "founder-fail@example.com")
    goal, run = await _start(db_session, user_id)
    failed = _search_body(
        str(run.id),
        "failed",
        error={"code": "deadline_exceeded", "message": "The search took too long."},
    )
    _use_sourcing(monkeypatch, FakeSourcing(failed))

    with pytest.raises(FounderSearchFailed):
        await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    result = await _read(db_session, user_id, goal, run)
    assert (result.status, result.error_code) == ("failed", "founder_search_failed")
    assert result.customers == []


async def test_a_retried_job_does_nothing(db_session, queue, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "founder-retry@example.com")
    goal, run = await _start(db_session, user_id)
    fake = FakeSourcing(_search_body(str(run.id)))
    _use_sourcing(monkeypatch, fake)
    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))
    finished = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)

    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    again = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert again.finished_at == finished.finished_at
    assert len(fake.sent) == 1


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_starting_over_http_needs_a_token(client):
    path = f"/api/goals/{uuid4()}/founder/products/{uuid4()}/customers"
    assert client.post(path).status_code == 401
    assert client.get(f"/api/goals/{uuid4()}/founder/products").status_code == 401


def test_a_bad_goal_id_over_http_is_a_422(client):
    headers = {"Authorization": f"Bearer {create_access_token(uuid4())}"}

    response = client.post(
        f"/api/goals/not-an-id/founder/products/{uuid4()}/customers", headers=headers
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
