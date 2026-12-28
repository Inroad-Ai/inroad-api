"""A customer answered: the reply, through the route. The model is a fake; the
database is real."""

from __future__ import annotations

import logging

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.auth import require_user_id
from app.core.llm.base import LLMTimeoutError
from app.db.session import get_db
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate
from app.journeys.founder import service as founder_service
from app.journeys.founder.schemas import FounderProductIn
from app.main import app
from app.models.outreach_draft import OutreachDraft
from app.pipelines.founder_customers.schemas.founder import Customer
from app.pipelines.founder_customers.services import outreach_contacts as contacts
from app.services.llm_resolver import ResolvedLLM
from tests.founder_customers.test_outreach import CUSTOMER
from tests.founder_customers.test_runs import PROFILE
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio

SECRET = "What would it cost for 90 people? Our secret plan."
DRAFT = {
    "headline": "asks for a price.",
    "wants": [
        {"ask": "A price", "answer": "It is $49 a month"},
        {"ask": "Works with Zendesk?", "answer": None},
    ],
    "greeting": "Hi Maya,",
    "lines": [
        {"text": "One seat is $49 a month.", "basis": "f3"},
        {"text": "I will come back to you on Zendesk.", "basis": "F99"},
    ],
}


class Model:
    def __init__(self, answer: dict | None = None, error: Exception | None = None) -> None:
        self.answer = answer or DRAFT
        self.error = error
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema, **_):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return schema.model_validate(self.answer)


def use(monkeypatch, model: Model) -> Model:
    from app.services import llm_resolver

    async def resolve(db, *, user_id, purpose):
        return ResolvedLLM(provider=model, owns_client=False)

    monkeypatch.setattr(llm_resolver, "resolve_provider", resolve)
    return model


@pytest.fixture
async def api(db_session):
    user = {}
    app.dependency_overrides[require_user_id] = lambda: user["id"]
    app.dependency_overrides[get_db] = lambda: db_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.sign_in = lambda user_id: user.update(id=user_id)
        yield client
    app.dependency_overrides.clear()


async def _setup(db_session, api, email: str):
    user_id = await make_user(db_session, email)
    goal = await goals_service.create_goal(
        db_session, user_id=user_id, body=GoalCreate(journey="founder", title="Sell", intent={})
    )
    product = await founder_service.create_product(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        body=FounderProductIn(
            intent={
                **PROFILE,
                "product": {**PROFILE["product"], "price": "$49 a month for each seat"},
            }
        ),
    )
    contact = await contacts.save_customer(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=product.id,
        customer=Customer.model_validate(CUSTOMER),
        competitors=[],
    )
    api.sign_in(user_id)
    at = f"/api/goals/{goal.id}/founder/outreach/{contact.person_id}/reply"
    return user_id, goal, at


async def test_a_reply_is_written_from_the_product_and_nothing_is_kept(
    db_session, api, monkeypatch, caplog
):
    _, _, at = await _setup(db_session, api, "founder-reply@example.com")
    model = use(monkeypatch, Model())
    caplog.set_level(logging.DEBUG)

    answer = await api.post(at, json={"their_message": SECRET, "wish": "Be brief"})

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["text"] == (
        "Hi Maya,\n\nOne seat is $49 a month.\n\nI will come back to you on Zendesk."
    )
    assert body["headline"] == "asks for a price"
    assert body["wants"][1] == {"ask": "Works with Zendesk?", "answer": None}
    # Only a fact that exists is joined to a line.
    assert [line["basis"] for line in body["lines"]] == ["F3", None]
    assert [(f["id"], f["title"]) for f in body["basis"]] == [("F3", "Price")]
    assert SECRET in model.prompts[0] and "Be brief" in model.prompts[0]
    assert "Acme Cloud" in model.prompts[0]
    ours = [r.getMessage() for r in caplog.records if not r.name.startswith("sqlalchemy")]
    assert not any(SECRET in m or "49 a month" in m for m in ours)
    assert list(await db_session.scalars(select(OutreachDraft))) == []


@pytest.mark.parametrize(
    "line", ["For 90 people it is $4410.", "Shall we talk on Thursday?", "I have read your blog."]
)
async def test_an_invented_price_day_or_relation_is_refused(db_session, api, monkeypatch, line):
    _, _, at = await _setup(db_session, api, "founder-reply-bad@example.com")
    model = use(monkeypatch, Model({"lines": [{"text": line}]}))

    answer = await api.post(at, json={"their_message": "Tell me more"})

    assert answer.status_code == 422
    assert answer.json()["error"]["code"] == "invalid_fact"
    assert len(model.prompts) == 2


async def test_a_number_the_founder_asked_for_is_allowed(db_session, api, monkeypatch):
    _, _, at = await _setup(db_session, api, "founder-reply-wish@example.com")
    use(monkeypatch, Model({"lines": [{"text": "Does Friday at 10:00 work?"}]}))

    answer = await api.post(
        at, json={"their_message": "Sure", "wish": "offer Friday 10:00", "current_reply": "Hi"}
    )

    assert answer.json()["text"] == "Does Friday at 10:00 work?"


async def test_a_model_that_does_not_answer_is_503(db_session, api, monkeypatch):
    _, _, at = await _setup(db_session, api, "founder-reply-503@example.com")
    use(monkeypatch, Model(error=LLMTimeoutError("slow")))

    answer = await api.post(at, json={"their_message": "Hello"})

    assert answer.status_code == 503
    assert answer.json()["error"]["code"] == "model_unavailable"


async def test_another_users_customer_is_not_found(db_session, api):
    _, _, at = await _setup(db_session, api, "founder-reply-owner@example.com")
    api.sign_in(await make_user(db_session, "founder-reply-stranger@example.com"))

    answer = await api.post(at, json={"their_message": "Hello"})

    assert answer.status_code == 404
    assert answer.json()["error"]["code"] == "goal_not_found"
