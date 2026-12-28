"""What Ask reads of a goal's workspace, and the changes a person approved there. Every
change goes through the service the app's own button uses, for that person's goal only."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.auth import require_user_id
from app.db import companies as companies_db
from app.journeys.founder import service as founder_service
from app.main import app
from app.models.company import Company
from app.models.do_not_contact import DoNotContact
from app.models.person import Person
from app.pipelines.founder_customers.db import founder_products
from app.routers import ask
from app.schemas.company import CompanyStage
from tests import test_internal_agents as internal
from tests.agents_tokens import bearer
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner
from tests.test_outreach_scheduling import _drafted, _row, _schedule
from tests.test_today import _company

caps, client, cap_for = internal.caps, internal.client, internal.cap_for


def _path(user, goal, what: str) -> str:
    return f"/internal/v1/users/{user}/goals/{goal}/{what}"


async def _read(client, user, goal, **params):
    response = await client.get(
        _path(user, goal, "workspace"), params=params, headers=await cap_for(user)
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _do(client, user, goal, **action):
    return await client.post(_path(user, goal, "actions"), json=action, headers=await cap_for(user))


async def _person(db, user, goal, name: str, **values) -> uuid.UUID:
    person = Person(
        user_id=user,
        goal_id=goal,
        name=name,
        role_category="other",
        dedup_key=name.lower(),
        **values,
    )
    db.add(person)
    await db.commit()
    return person.id


async def test_the_workspace_lists_what_can_be_acted_on_and_no_address(client, db_session, mail):
    user = await _owner(db_session, "read@workspace.test")
    goal, person = await _drafted(db_session, user, "acme.com")
    await _schedule(db_session, user, goal, person, datetime.now(UTC) + timedelta(hours=1))
    await _company(db_session, user, "replied.com", CompanyStage.responded)
    await _do(client, user, goal, do="block", kind="email", value="jane@quiet.com")

    seen = await _read(client, user, goal)

    assert {c["domain"] for c in seen["companies"]} == {"acme.com", "replied.com"}
    assert str(person) in {p["id"] for p in seen["people"]}
    assert "reply" in [t["kind"] for t in seen["today"]]
    assert [s["person_id"] for s in seen["scheduled"]] == [str(person)]
    assert [d["body"] for d in seen["drafts"]] == ["b"]
    assert seen["do_not_contact"] == [{"kind": "email", "value": "j***@quiet.com"}]
    address = await db_session.scalar(select(Person.email).where(Person.id == person))
    assert address and address not in str(seen)


async def test_a_search_narrows_companies_and_people(client, db_session):
    user = await _owner(db_session, "search@workspace.test")
    goal = await goal_id_for(db_session, user)
    await _company(db_session, user, "acme.com")
    await _company(db_session, user, "other.com")
    await _person(db_session, user, goal, "Ada Acme")
    await _person(db_session, user, goal, "Bo 100%")

    seen = await _read(client, user, goal, search="acme")

    assert [c["domain"] for c in seen["companies"]] == ["acme.com"]
    assert {p["name"] for p in seen["people"]} == {"Ada Acme", "Founder of acme.com"}
    assert not (await _read(client, user, goal, search="%"))["companies"]


async def test_a_search_finds_a_company_by_its_name(client, db_session):
    user = await _owner(db_session, "name@workspace.test")
    goal = await goal_id_for(db_session, user)
    company = await db_session.get(Company, await _company(db_session, user, "cht.example"))
    company.homepage_title = "Calderdale and Huddersfield Trust"
    await db_session.commit()
    await _company(db_session, user, "other.example")

    seen = await _read(client, user, goal, search="calderdale")

    assert [c["domain"] for c in seen["companies"]] == ["cht.example"]


async def test_companies_move_together(client, db_session):
    user = await _owner(db_session, "move@workspace.test")
    goal = await goal_id_for(db_session, user)
    ids = [str(await _company(db_session, user, d)) for d in ("one.com", "two.com")]

    response = await _do(client, user, goal, do="move_companies", company_ids=ids, stage="closed")

    assert (response.status_code, response.json()) == (200, {"changed": 2})
    assert {c["stage"] for c in (await _read(client, user, goal))["companies"]} == {"closed"}


async def test_one_unknown_company_changes_none(client, db_session):
    user = await _owner(db_session, "all@workspace.test")
    other = await _owner(db_session, "other@workspace.test")
    goal = await goal_id_for(db_session, user)
    mine = str(await _company(db_session, user, "mine.com"))
    theirs = str(await _company(db_session, other, "theirs.com"))

    response = await _do(
        client, user, goal, do="move_companies", company_ids=[mine, theirs], stage="closed"
    )

    assert response.status_code == 404
    assert (await _read(client, user, goal))["companies"][0]["stage"] == "researched"


async def test_someone_elses_goal_is_not_found(client, db_session):
    user = await _owner(db_session, "me@workspace.test")
    other = await _owner(db_session, "them@workspace.test")
    goal = await goal_id_for(db_session, other)

    response = await _do(client, user, goal, do="block", kind="domain", value="acme.com")

    assert response.json()["error"]["code"] == "goal_not_found"
    assert (
        await client.get(_path(user, goal, "workspace"), headers=await cap_for(user))
    ).status_code == 404


@pytest.mark.parametrize("what", ["workspace", "actions"])
async def test_no_live_turn_means_no_access(client, db_session, what):
    user = await _owner(db_session, "cap@workspace.test")
    goal = await goal_id_for(db_session, user)
    call = client.get if what == "workspace" else client.post

    assert (await call(_path(user, goal, what))).status_code == 403


async def test_a_change_needs_the_write_scope(client, db_session):
    user = await _owner(db_session, "scope@workspace.test")
    goal = await goal_id_for(db_session, user)

    response = await client.post(
        _path(user, goal, "actions"),
        json={"do": "block", "kind": "domain", "value": "acme.com"},
        headers={**bearer("tools:read"), **(await cap_for(user))},
    )

    assert response.status_code == 403


async def test_rating_noting_and_finishing_today(client, db_session):
    user = await _owner(db_session, "rate@workspace.test")
    goal = await goal_id_for(db_session, user)
    company = str(await _company(db_session, user, "replied.com", CompanyStage.responded))
    await companies_db.update_company(
        db_session, user_id=user, goal_id=goal, company_id=company, values={"notes": "First."}
    )

    item = {"kind": "reply", "company_id": company}
    assert (await _do(client, user, goal, do="today", items=[item])).status_code == 200
    noted = await _do(client, user, goal, do="note_company", company_id=company, note="Second.")
    rated = await _do(client, user, goal, do="rate_companies", company_ids=[company], verdict="up")

    assert (noted.status_code, rated.status_code) == (200, 200)
    seen = await _read(client, user, goal)
    assert not seen["today"] and seen["companies"][0]["notes"] == "First.\nSecond."
    undone = await _do(client, user, goal, do="today", items=[item], undo=True)
    assert undone.status_code == 200 and (await _read(client, user, goal))["today"]


async def test_people_move_and_get_an_outcome(client, db_session):
    user = await _owner(db_session, "people@workspace.test")
    goal = await goal_id_for(db_session, user, "general")
    person = str(await _person(db_session, user, goal, "Ada", org_name="Acme"))

    await _do(client, user, goal, do="move_people", person_ids=[person], stage="replied")
    await _do(client, user, goal, do="person_outcome", person_ids=[person], outcome="wrong_person")

    seen = (await _read(client, user, goal))["people"][0]
    assert (seen["org"], seen["stage"], seen["outcome"]) == ("Acme", "replied", "wrong_person")


async def test_not_now_is_for_people_to_meet(client, db_session):
    user = await _owner(db_session, "notnow@workspace.test")
    goal = await goal_id_for(db_session, user, "meet_people")
    person = str(await _person(db_session, user, goal, "Ada"))

    assert (await _do(client, user, goal, do="not_now", person_ids=[person])).status_code == 200
    assert (await _read(client, user, goal))["people"][0]["not_now"] is True
    await _do(client, user, goal, do="not_now", person_ids=[person], undo=True)
    assert (await _read(client, user, goal))["people"][0]["not_now"] is False


@pytest.mark.parametrize(
    ("journey", "action"),
    [
        (
            "founder",
            {"do": "move_companies", "company_ids": [str(uuid.uuid4())], "stage": "closed"},
        ),
        ("job_seeker", {"do": "not_now", "person_ids": [str(uuid.uuid4())]}),
        (
            "job_seeker",
            {
                "do": "leave_out_customers",
                "product_id": str(uuid.uuid4()),
                "names": ["Acme"],
                "reason": "other",
            },
        ),
    ],
)
async def test_an_action_of_another_journey_says_so(client, db_session, journey, action):
    user = await _owner(db_session, f"{journey}-{action['do']}@workspace.test")
    goal = await goal_id_for(db_session, user, journey)

    response = await _do(client, user, goal, **action)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_for_this_goal"


async def test_a_customer_is_left_out_and_put_back(client, db_session):
    user = await _owner(db_session, "founder@workspace.test")
    goal = await goal_id_for(db_session, user, "founder")
    product = await founder_products.create_product(
        db_session, user_id=user, goal_id=goal, intent={}
    )
    action = {
        "do": "leave_out_customers",
        "product_id": str(product.id),
        "names": ["Acme Clinics"],
        "reason": "too_big",
    }

    async def left_out() -> list[str]:
        found = await founder_service.get_product(
            db_session, user_id=user, goal_id=goal, product_id=product.id
        )
        return [left["name"] for left in found.intent["not_a_fit"]]

    assert (await _do(client, user, goal, **action)).status_code == 200
    assert await left_out() == ["Acme Clinics"]
    assert (await _do(client, user, goal, **action, undo=True)).status_code == 200
    assert await left_out() == []


async def test_blocking_and_unblocking_by_value(client, db_session):
    user = await _owner(db_session, "block@workspace.test")
    goal = await goal_id_for(db_session, user)
    entry = {"kind": "domain", "value": "Acme.com"}

    assert (await _do(client, user, goal, do="block", **entry)).status_code == 200
    assert (await _do(client, user, goal, do="unblock", **entry)).status_code == 200
    assert not (await db_session.scalars(select(DoNotContact))).all()
    assert (await _do(client, user, goal, do="unblock", **entry)).status_code == 404
    bad = await _do(client, user, goal, do="block", kind="email", value="not an address")
    assert bad.status_code == 422


async def test_a_waiting_email_is_taken_back(client, db_session, mail):
    user = await _owner(db_session, "cancel@workspace.test")
    goal, person = await _drafted(db_session, user, "acme.com")
    await _schedule(db_session, user, goal, person, datetime.now(UTC) + timedelta(hours=1))
    draft = (await _read(client, user, goal))["scheduled"][0]["id"]

    assert (await _do(client, user, goal, do="cancel_emails", draft_ids=[draft])).status_code == 200
    assert (await _row(db_session, person)).scheduled_for is None
    again = await _do(client, user, goal, do="cancel_emails", draft_ids=[draft])
    assert again.json()["error"]["code"] == "scheduled_email_not_found"


async def test_an_unknown_action_is_refused(client, db_session):
    user = await _owner(db_session, "unknown@workspace.test")
    goal = await goal_id_for(db_session, user)

    assert (await _do(client, user, goal, do="delete_account")).status_code == 422


async def test_ask_is_told_whose_page_is_open_and_never_someone_elses(db_session, monkeypatch):
    user = await _owner(db_session, "page@workspace.test")
    other = await _owner(db_session, "page-other@workspace.test")
    goal = await goal_id_for(db_session, user)
    mine = await _company(db_session, user, "mine.com")
    theirs = await _company(db_session, other, "theirs.com")
    person = await _person(db_session, user, goal, "Ada")
    sent: list[dict] = []

    @asynccontextmanager
    async def session():
        yield db_session

    async def mint(user_id):
        return "cap"

    async def stream(*args, json, **kwargs):
        sent.append(json)

        async def empty():
            yield b""

        return empty()

    monkeypatch.setattr(ask, "async_session_factory", session)
    monkeypatch.setattr(ask.agent_capability, "mint", mint)
    monkeypatch.setattr(ask.agents_client, "available", lambda: True)
    monkeypatch.setattr(ask.agents_client, "stream", stream)
    app.dependency_overrides[require_user_id] = lambda: user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            for viewing in (mine, person, theirs, None):
                body = {"text": "Move this", "goal_id": str(goal)}
                body |= {"viewing_id": str(viewing)} if viewing else {}
                response = await c.post("/api/ask/threads/thread-mine1/messages", json=body)
                assert response.status_code == 200
    finally:
        app.dependency_overrides.clear()

    assert [s["viewing"] for s in sent] == [
        {"kind": "company", "id": str(mine), "name": "mine.com"},
        {"kind": "person", "id": str(person), "name": "Ada"},
        None,
        None,
    ]


async def test_the_workspace_counts_every_stage_past_the_rows_it_lists(
    client, db_session, monkeypatch
):
    monkeypatch.setattr("app.services.agent_workspace._LIMIT", 1)
    user = await _owner(db_session, "counts@workspace.test")
    other = await _owner(db_session, "counts-other@workspace.test")
    goal = await goal_id_for(db_session, user)
    for domain, stage in (
        ("a.com", CompanyStage.researched),
        ("b.com", CompanyStage.researched),
        ("c.com", CompanyStage.contacted),
    ):
        await _company(db_session, user, domain, stage)
    await _company(db_session, other, "theirs.com", CompanyStage.closed)
    await _person(db_session, user, goal, "Ada", stage="contacted")
    await _person(db_session, user, goal, "Bo")

    seen = await _read(client, user, goal, search="a.com")

    assert len(seen["companies"]) == 1
    assert seen["companies_by_stage"] == {"researched": 2, "contacted": 1}
    # Each company came with its founder.
    assert seen["people_by_stage"] == {"found": 4, "contacted": 1}
