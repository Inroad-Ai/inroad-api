"""When a search is saved, the first message to its best customers is written
ahead, so opening the writer saves a draft without waiting for the model.
Nothing is saved as a draft or sent ahead, and a message is used once, only
for the same facts."""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import func, select

from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.schemas.founder import Customer
from app.pipelines.founder_customers.services import founder_runs, write_ahead
from app.services import outreach_founder_ready
from tests.career_arc_builders import FakeRedis
from tests.founder_customers.test_outreach import (
    CUSTOMER,
    GOOD,
    GOVSTAR,
    GOVSTAR_PAGE,
    Sequence,
    _contact,
    _finished_run,
    _founder,
    _govstar_draft,
    _written,
    queue,  # noqa: F401
    site,  # noqa: F401
)
from tests.test_outreach import FakeProvider

pytestmark = pytest.mark.usefixtures("site")


@pytest.fixture
def ready(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(outreach_founder_ready, "get_arq_pool", lambda: fake)
    return fake


async def _ahead(db_session, user_id, goal, product_id, run, provider) -> int:
    view = await founder_runs.read_run(db_session, user_id=user_id, run=run)
    return await write_ahead.write_ahead(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=product_id,
        view=view,
        provider=provider,
    )


async def _count(db_session, model, user_id) -> int:
    return await db_session.scalar(
        select(func.count()).select_from(model).where(model.user_id == user_id)
    )


async def test_saving_a_search_queues_the_write_ahead(monkeypatch):
    pool = FakeRedis()
    monkeypatch.setattr(write_ahead, "get_arq_pool", lambda: pool)
    run_id = UUID("6c1a6b52-0c8a-4f0e-9a49-3b7d3f0f2b11")
    user_id = UUID("0b6f2d4e-2f8a-4a77-9d2b-3f1c1d2e9a10")

    await write_ahead.queue(run_id, user_id)

    assert pool.enqueued == [(write_ahead.JOB, (str(run_id), str(user_id)))]


async def test_the_best_customers_are_written_ahead_and_nothing_is_saved(
    db_session,
    queue,  # noqa: F811
    ready,
):
    user_id, goal, product = await _founder(db_session, email="ahead@founder.test")
    others = [
        {**CUSTOMER, "name": f"Acme {i}", "url": f"https://acme{i}.io", "rank": i}
        for i in range(2, 6)
    ]
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER, *others])
    provider = FakeProvider(GOOD)

    written = await _ahead(db_session, user_id, goal, product.id, run, provider)

    assert written == write_ahead.TOP == len(provider.prompts)
    assert len([k for k in ready.values if k.startswith("inroad:founder-ready:")]) == 3
    assert await _count(db_session, Person, user_id) == 0
    assert await _count(db_session, OutreachDraft, user_id) == 0
    # Run again: nothing new to write.
    assert await _ahead(db_session, user_id, goal, product.id, run, provider) == 0


async def test_opening_the_writer_uses_the_message_written_ahead(
    db_session,
    queue,  # noqa: F811
    ready,
    site,  # noqa: F811
):
    site["page"] = GOVSTAR_PAGE
    user_id, goal, product = await _founder(db_session, email="ahead-open@founder.test")
    reachable = {**GOVSTAR, "contact": CUSTOMER["contact"]}
    run = await _finished_run(db_session, user_id, goal, product.id, [reachable])
    good = _govstar_draft("I saw that you build digital services for government.")
    good = good.model_copy(
        update={"email_body": good.email_body.replace("Hi GovStar team", "Hi Maya")}
    )
    await _ahead(db_session, user_id, goal, product.id, run, FakeProvider(good))
    out = await _contact(db_session, user_id, goal, product.id, run)

    provider, drafts = await _written(db_session, user_id, goal, out.person_id, FakeProvider(good))

    assert provider.prompts == []
    assert [d.channel for d in drafts] == ["email", "linkedin"]
    assert drafts[0].subject == good.email_subject
    # The site was read once, ahead, and kept with the contact.
    assert site["asked"] == ["govstar.us"]
    # Used once: asking again writes a new one.
    again, _ = await _written(db_session, user_id, goal, out.person_id, FakeProvider(good))
    assert len(again.prompts) == 1


async def test_nothing_is_written_for_someone_without_an_email(
    db_session,
    queue,  # noqa: F811
    ready,
):
    user_id, goal, product = await _founder(db_session, email="ahead-none@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [GOVSTAR])
    provider = FakeProvider(GOOD)

    assert await _ahead(db_session, user_id, goal, product.id, run, provider) == 0
    assert provider.prompts == []


async def test_a_message_written_for_other_facts_is_not_used(
    db_session,
    queue,  # noqa: F811
    ready,
):
    user_id, goal, product = await _founder(db_session, email="ahead-stale@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    await _ahead(db_session, user_id, goal, product.id, run, FakeProvider(GOOD))
    row = await products_db.get_product(
        db_session, user_id=user_id, goal_id=goal.id, product_id=product.id
    )
    intent = dict(row.intent)
    intent["product"] = {**intent["product"], "one_liner": "Labs for Docker teams."}
    row.intent = intent
    await db_session.commit()
    out = await _contact(db_session, user_id, goal, product.id, run)

    provider, _ = await _written(db_session, user_id, goal, out.person_id)

    assert len(provider.prompts) == 1


async def test_a_customer_already_started_is_not_written_ahead(
    db_session,
    queue,  # noqa: F811
    ready,
):
    user_id, goal, product = await _founder(db_session, email="ahead-started@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    await _contact(db_session, user_id, goal, product.id, run)
    provider = FakeProvider(GOOD)

    assert await _ahead(db_session, user_id, goal, product.id, run, provider) == 0
    assert provider.prompts == []


async def test_without_redis_the_writer_still_drafts(db_session, queue):  # noqa: F811
    user_id, goal, product = await _founder(db_session, email="ahead-none@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)

    provider, drafts = await _written(db_session, user_id, goal, out.person_id)

    assert len(provider.prompts) == 1 and len(drafts) == 2


async def test_write_ahead_makes_one_model_call_per_customer_at_most(
    db_session,
    queue,  # noqa: F811
    ready,
):
    user_id, goal, product = await _founder(db_session, email="ahead-cap@founder.test")
    others = [
        {**CUSTOMER, "name": f"Acme {i}", "url": f"https://acme{i}.io", "rank": i}
        for i in range(2, 6)
    ]
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER, *others])
    wrong = GOOD.model_copy(update={"email_body": GOOD.email_body.replace("Hi Maya,", "Hi there,")})
    provider = Sequence(*[wrong] * 9)

    written = await _ahead(db_session, user_id, goal, product.id, run, provider)

    # Every draft broke the rules: one try each, never the writer's three.
    assert written == 0
    assert len(provider.prompts) == write_ahead.TOP


async def test_a_customer_being_written_ahead_is_not_written_twice(
    db_session,
    queue,  # noqa: F811
    ready,
):
    user_id, goal, product = await _founder(db_session, email="ahead-busy@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    assert await outreach_founder_ready.claim(
        user_id, product.id, Customer.model_validate(CUSTOMER)
    )
    provider = FakeProvider(GOOD)

    assert await _ahead(db_session, user_id, goal, product.id, run, provider) == 0
    assert provider.prompts == []


async def test_opening_the_writer_waits_for_the_message_being_written_ahead(
    db_session,
    queue,  # noqa: F811
    ready,
    monkeypatch,
):
    user_id, goal, product = await _founder(db_session, email="ahead-wait@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    await _ahead(db_session, user_id, goal, product.id, run, FakeProvider(GOOD))
    (key,) = [k for k in ready.values if k.startswith("inroad:founder-ready:")]
    # The write-ahead is still writing when the founder opens the writer.
    message = ready.values.pop(key)
    customer = Customer.model_validate(CUSTOMER)
    assert await outreach_founder_ready.claim(user_id, product.id, customer)
    waited: list[float] = []

    async def finish_writing(seconds: float) -> None:
        waited.append(seconds)
        ready.values[key] = message
        await outreach_founder_ready.release(user_id, product.id, customer)

    monkeypatch.setattr(outreach_founder_ready, "_pause", finish_writing)
    out = await _contact(db_session, user_id, goal, product.id, run)

    provider, drafts = await _written(db_session, user_id, goal, out.person_id, FakeProvider(GOOD))

    assert len(waited) == 1
    assert provider.prompts == []
    assert drafts[0].subject == GOOD.email_subject
