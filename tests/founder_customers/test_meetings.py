"""The call with a customer and what they decided, through the routes. The model
is a fake; the database is real."""

# ruff: noqa: F811 - the imported fixture is used by name
from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.goals import service as goals_service
from app.goals.schemas import GoalCreate
from app.journeys.founder import service as founder_service
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.founder_customers.services import outreach_contacts as contacts
from tests.founder_customers.test_outreach import CUSTOMER, customer
from tests.founder_customers.test_replies import Model, api, use  # noqa: F401 - fixture
from tests.founder_customers.test_runs import PROFILE
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio

WHEN = "2027-01-06T11:00:00+05:00"
PREP = {
    "aim": "Agree on a two week trial.",
    "say": [
        {"text": "Ask about their Docker hiring.", "fact": "F2"},
        {"text": "Mention their 900 engineers.", "fact": "F2"},
        {"text": "Ask about something else.", "fact": "F99"},
    ],
    "they_may_ask": [
        {"question": "What do you charge?", "answer": "We charge $5000.", "origin": "product"}
    ],
    "checklist": [],
}


async def _setup(db_session, api, email: str):
    user_id = await make_user(db_session, email)
    goal = await goals_service.create_goal(
        db_session,
        user_id=user_id,
        body=GoalCreate(journey="founder", title="Find customers", intent=PROFILE),
    )
    product = (
        await founder_service.list_products(db_session, user_id=user_id, goal_id=goal.id)
    ).items[0]
    contact = await contacts.save_customer(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=product.id,
        customer=customer(),
        competitors=[],
    )
    api.sign_in(user_id)
    base = f"/api/goals/{goal.id}/founder"
    return user_id, goal, contact.person_id, base, f"{base}/customers/{contact.person_id}"


async def _stage(db_session, person_id) -> str:
    return await db_session.scalar(select(Person.stage).where(Person.id == person_id))


async def test_a_call_is_planned_listed_and_removed(db_session, api):
    _, _, person_id, base, at = await _setup(db_session, api, "call-plan@founder.test")

    made = await api.put(f"{at}/meeting", json={"starts_at": WHEN})
    page = (await api.get(f"{at}/call")).json()

    assert made.status_code == 200 and made.json()["starts_at"] == "2027-01-06T06:00:00Z"
    assert page["company"] == CUSTOMER["name"] and page["name"] == "Maya Rao"
    assert page["meeting"]["status"] == "planned" and page["deal"] is None
    assert [s["key"] for s in page["timeline"]] == ["found"]
    listed = (await api.get(f"{base}/calls")).json()
    assert listed == [
        {
            "person_id": str(person_id),
            "starts_at": "2027-01-06T06:00:00Z",
            "meeting_status": "planned",
            "result": None,
            "lost_reason": None,
        }
    ]
    assert (await api.delete(f"{at}/meeting")).status_code == 204
    assert (await api.delete(f"{at}/meeting")).status_code == 404


async def test_prep_keeps_only_lines_with_a_saved_fact(db_session, api, monkeypatch):
    _, _, _, _, at = await _setup(db_session, api, "call-prep@founder.test")
    early = await api.post(f"{at}/meeting/prep")
    assert early.json()["error"]["code"] == "meeting_not_found"
    await api.put(f"{at}/meeting", json={"starts_at": WHEN})
    model = use(monkeypatch, Model(PREP))

    prep = (await api.post(f"{at}/meeting/prep")).json()["prep"]

    assert prep["say"] == [{"text": "Ask about their Docker hiring.", "source": "acmecloud.io"}]
    assert prep["they_may_ask"] == [
        {"question": "What do you charge?", "answer": None, "source": None}
    ]
    assert "DATA" in model.prompts[0] and "maya@acmecloud.io" not in model.prompts[0]
    changed = await api.put(f"{at}/meeting/prep", json={"aim": "Get a yes."})
    assert changed.json()["prep"]["aim"] == "Get a yes."


async def test_the_notes_are_summed_up_and_saved(db_session, api, monkeypatch):
    _, _, person_id, _, at = await _setup(db_session, api, "call-notes@founder.test")
    await api.put(f"{at}/meeting", json={"starts_at": WHEN})
    use(monkeypatch, Model({"promises": [{"text": "Send the start guide"}]}))

    summary = await api.post(f"{at}/meeting/summary", json={"notes": "Send the start guide."})
    done = await api.put(
        f"{at}/meeting/outcome",
        json={"notes": "Send the start guide.", "promises": summary.json()["promises"]},
    )

    assert done.json()["status"] == "done"
    assert await _stage(db_session, person_id) == "found"


async def test_a_yes_closes_the_customer_and_can_be_undone(db_session, api):
    user_id, goal, person_id, base, at = await _setup(db_session, api, "call-won@founder.test")
    await api.put(f"{at}/meeting", json={"starts_at": WHEN})
    await api.put(f"{at}/meeting/outcome", json={"notes": "They want it"})
    waiting = OutreachDraft(
        user_id=user_id,
        goal_id=goal.id,
        person_id=person_id,
        channel="email",
        sequence_index=2,
        subject="Following up",
        body="Hi",
        scheduled_for=datetime(2027, 2, 1, tzinfo=UTC),
    )
    db_session.add(waiting)
    await db_session.commit()

    won = await api.put(f"{at}/result", json={"result": "won", "agreed": " $98 a month "})

    body = won.json()
    assert won.status_code == 200, body
    assert body["deal"]["result"] == "won" and body["deal"]["agreed"] == "$98 a month"
    assert body["customer_number"] == 1 and body["days_to_yes"] is not None
    assert {s["key"] for s in body["timeline"]} == {"found", "call", "won"}
    assert await _stage(db_session, person_id) == "closed"
    await db_session.refresh(waiting)
    assert waiting.scheduled_for is None

    again = await api.put(f"{at}/result", json={"result": "won"})
    assert again.json()["deal"]["decided_at"] == body["deal"]["decided_at"]
    assert (await api.delete(f"{at}/result")).status_code == 204
    assert await _stage(db_session, person_id) == "found"


async def test_not_yet_leaves_the_stage_alone(db_session, api):
    _, _, person_id, _, at = await _setup(db_session, api, "call-notyet@founder.test")

    answer = await api.put(f"{at}/result", json={"result": "not_yet"})

    assert answer.json()["customer_number"] is None
    assert await _stage(db_session, person_id) == "found"
    wrong = await api.put(f"{at}/result", json={"result": "maybe"})
    assert wrong.status_code == 422


async def test_another_user_cannot_see_or_change_it(db_session, api):
    _, _, _, base, at = await _setup(db_session, api, "call-mine@founder.test")
    other = await make_user(db_session, "call-other@founder.test")
    api.sign_in(other)

    for response in (
        await api.get(f"{at}/call"),
        await api.put(f"{at}/result", json={"result": "won"}),
        await api.put(f"{at}/meeting", json={"starts_at": WHEN}),
        await api.get(f"{base}/calls"),
    ):
        assert response.status_code == 404
    _, _, _, mine, _ = await _setup(db_session, api, "call-third@founder.test")
    missing = await api.get(f"{mine}/customers/{uuid4()}/call")
    assert missing.json()["error"]["code"] == "founder_contact_not_found"


async def test_a_saved_company_opens_the_same_call_and_closes(db_session, api):
    user_id, goal, person_id, base, _ = await _setup(db_session, api, "call-co@founder.test")
    company = Company(user_id=user_id, goal_id=goal.id, domain="acmecloud.io", stage="responded")
    db_session.add(company)
    await db_session.commit()
    at = f"{base}/customers/{company.id}"

    assert (await api.get(f"{at}/call")).json()["person_id"] == str(person_id)
    won = await api.put(f"{at}/result", json={"result": "won"})

    assert won.status_code == 200
    await db_session.refresh(company)
    assert company.stage == "closed"
    assert (await api.delete(f"{at}/result")).status_code == 204
    await db_session.refresh(company)
    assert company.stage == "responded"
