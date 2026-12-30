"""What agents' Market Mapper works from for a founder goal: the product, the
customer types and the latest customer search, with proof quotes as found."""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.pipelines.founder_customers.db import founder_results as founder_results_db
from app.services import agent_founder_brief
from tests.founder_customers.test_agent_stages import _customer
from tests.founder_customers.test_runs import _start
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user


async def test_the_input_is_the_product_the_types_and_the_latest_customers(db_session, monkeypatch):
    from app.goals import dispatch
    from tests.career_arc_builders import FakeRedis

    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: FakeRedis())
    owner = await make_user(db_session, "brief@founder.test")
    goal, run = await _start(db_session, owner)
    await founder_results_db.save_founder_result(
        db_session,
        user_id=owner,
        pipeline_run_id=run.id,
        result={"customers": [_customer("Acme", person=True).model_dump(mode="json")]},
    )

    found = await agent_founder_brief.brief_input(db_session, user_id=owner, goal_id=goal.id)

    assert found["product"]["name"]
    assert found["customer_types"][0]["name"]
    assert found["customers"][0]["domain"] == "acme.com"
    assert found["customers"][0]["buyer"] == {"name": "Ana", "title": None}


async def test_each_tool_the_site_names_comes_with_the_page_that_says_it(db_session, monkeypatch):
    from app.goals import dispatch
    from app.journeys.founder import service as founder_service
    from tests.career_arc_builders import FakeRedis
    from tests.founder_customers.test_runs import _goal

    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: FakeRedis())
    owner = await make_user(db_session, "brief-tools@founder.test")
    goal = await _goal(db_session, owner)
    product = await founder_service.brief_product(db_session, user_id=owner, goal_id=goal.id)
    before = await agent_founder_brief.brief_input(db_session, user_id=owner, goal_id=goal.id)
    run = await founder_service.start_product_read(
        db_session,
        user_id=owner,
        goal_id=goal.id,
        product_id=product.id,
        website="https://labsprint.test",
    )
    said = {"value": "Slack", "quote": "Works with Slack", "url": "https://labsprint.test/apps"}
    await founder_results_db.save_founder_result(
        db_session,
        user_id=owner,
        pipeline_run_id=run.id,
        result={"product": {"works_with": [said, {"value": "Guessed"}]}},
    )

    found = await agent_founder_brief.brief_input(db_session, user_id=owner, goal_id=goal.id)

    assert before["product"]["works_with_pages"] == []
    assert found["product"]["works_with_pages"] == [
        {"name": "Slack", "quote": "Works with Slack", "url": "https://labsprint.test/apps"}
    ]


async def test_the_brief_follows_the_product_it_was_last_asked_for(db_session):
    from app.journeys.founder import service as founder_service
    from app.journeys.founder.schemas import FounderProductIn
    from tests.founder_customers.test_runs import PROFILE, _goal

    owner = await make_user(db_session, "brief-two@founder.test")
    goal = await _goal(db_session, owner)
    second = await founder_service.create_product(
        db_session,
        user_id=owner,
        goal_id=goal.id,
        body=FounderProductIn(intent={"product": {**PROFILE["product"], "name": "Second"}}),
    )

    first = await agent_founder_brief.brief_input(db_session, user_id=owner, goal_id=goal.id)
    await agent_founder_brief.choose_product(
        db_session, user_id=owner, goal_id=goal.id, product_id=second.id
    )
    chosen = await agent_founder_brief.brief_input(db_session, user_id=owner, goal_id=goal.id)

    assert first["product"]["name"] == "LabSprint"
    assert chosen["product"]["name"] == "Second" and chosen["customers"] == []


async def test_a_job_search_goal_has_no_founder_brief(db_session):
    owner = await make_user(db_session, "brief-job@founder.test")
    with pytest.raises(AppError) as refused:
        await agent_founder_brief.brief_input(
            db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
        )
    assert refused.value.code == "not_a_founder_goal"


async def test_the_brief_is_started_and_read_through_the_api():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        paths = (await client.get("/openapi.json")).json()["paths"]
    assert "post" in paths["/api/founder-brief"]
    assert (
        "get" in paths["/api/founder-brief/latest"]
        and "get" in paths["/api/founder-brief/{job_id}"]
    )


async def test_an_industry_is_explored_through_the_api():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        paths = (await client.get("/openapi.json")).json()["paths"]
    assert "post" in paths["/api/industries"] and "get" in paths["/api/industries/{job_id}"]


async def test_a_journey_recommendation_is_asked_through_the_api():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        paths = (await client.get("/openapi.json")).json()["paths"]
    assert "post" in paths["/api/journey-recommendation"]


async def test_the_journey_facts_come_from_the_draft_and_the_resume_never_links(db_session):
    from app.schemas.onboarding import DraftRowIn, OnboardingDraftIn
    from app.services import agent_journey
    from app.services.onboarding import drafts
    from tests.test_outreach import _make_profile

    owner = await make_user(db_session, "journey-facts@onboarding.test")
    assert await agent_journey.facts_for(db_session, user_id=owner) == {}

    await drafts.save_draft(
        db_session,
        user_id=owner,
        body=OnboardingDraftIn(
            step=3,
            rows=[
                DraftRowIn(key="role", value="Founder"),
                DraftRowIn(key="company", value="Bookly"),
                DraftRowIn(key="github", value="https://github.com/someone"),
            ],
            about="I run a booking app for clinics",
            goal="",
        ),
    )
    await _make_profile(db_session, owner)

    facts = await agent_journey.facts_for(db_session, user_id=owner)

    assert facts["Role"] == "Founder" and facts["Company"] == "Bookly"
    assert facts["Skills"] == "Python, Postgres, Kafka"
    assert facts["Latest title"] == "Senior Backend Engineer"
    assert "github" not in str(facts).lower()


async def test_the_relay_uses_the_scope_a_route_asks_for(monkeypatch):
    import httpx

    from app.routers import tailor
    from app.services import agents_client

    scopes: list[str] = []

    async def call(method, path, *, scope, **kwargs):
        scopes.append(scope)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(agents_client, "available", lambda: True)
    monkeypatch.setattr(agents_client, "call", call)

    await tailor._relay("POST", "/v1/journey-recommendation", scope="plans:read", json={})
    await tailor._relay("POST", "/v1/tailor", json={})
    assert scopes == ["plans:read", "plans:write"]
