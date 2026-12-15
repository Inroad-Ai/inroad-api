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
