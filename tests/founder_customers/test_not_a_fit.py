"""A founder says a company is not a fit: it leaves the list, the next search is
told to leave it out, nothing waiting for it is sent, and it can be put back."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.errors import AppError
from app.journeys.founder import service as founder_service
from app.journeys.founder.schemas import FounderIntent, FounderProductIn, NotAFitIn
from app.outreach_auto import service as auto_service
from app.pipelines.founder_customers.services import left_out
from app.schemas.settings import SendingMode
from app.services import outreach_queue, outreach_scheduling
from app.services import settings as settings_service
from tests.founder_customers.test_outreach import (
    CUSTOMER,
    _contact,
    _finished_run,
    _founder,
    _written,
    queue,  # noqa: F401 - fixture
    site,  # noqa: F401 - fixture
)
from tests.helpers import make_user

OTHER = {**CUSTOMER, "name": "Bolt Labs", "url": "https://boltlabs.example.com/", "rank": 2}


async def _mark(db, user_id, goal, product_id, **body):
    body = {"name": "Acme Cloud", "reason": "wrong_kind", **body}
    return await founder_service.mark_not_a_fit(
        db,
        user_id=user_id,
        goal_id=goal.id,
        product_id=product_id,
        body=NotAFitIn(**body),
    )


async def _read(db, user_id, goal, product_id):
    return await founder_service.get_latest_run(
        db, user_id=user_id, goal_id=goal.id, product_id=product_id
    )


async def test_a_left_out_company_leaves_the_list_and_can_be_put_back(db_session, queue):  # noqa: F811
    user_id, goal, product = await _founder(db_session, "fit@founder.test")
    await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER, OTHER])

    await _mark(db_session, user_id, goal, product.id)

    run = await _read(db_session, user_id, goal, product.id)
    assert [(c.name, c.rank) for c in run.customers] == [("Bolt Labs", 2)]
    assert [(x.name, x.reason) for x in run.left_out] == [("Acme Cloud", "wrong_kind")]

    await founder_service.put_back(
        db_session, user_id=user_id, goal_id=goal.id, product_id=product.id, name="acme cloud"
    )
    run = await _read(db_session, user_id, goal, product.id)
    assert [c.name for c in run.customers] == ["Acme Cloud", "Bolt Labs"]
    assert run.left_out == []


async def test_the_next_search_is_told_and_saving_the_product_keeps_the_list(db_session, queue):  # noqa: F811
    user_id, goal, product = await _founder(db_session, "keep@founder.test")

    saved = await _mark(
        db_session, user_id, goal, product.id, reason="too_big", leave_out_kind=True
    )
    profile = FounderIntent.model_validate(saved.intent).to_profile()
    assert "Acme Cloud" in profile.exclude.companies
    assert "giants" in profile.exclude.kinds

    # The product page saves what it holds, which never names the left-out list.
    body = {k: v for k, v in saved.intent.items() if k != "not_a_fit"}
    updated = await founder_service.update_product(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=product.id,
        body=FounderProductIn(intent=body),
    )
    assert [x["name"] for x in updated.intent["not_a_fit"]] == ["Acme Cloud"]


async def test_nothing_waiting_for_a_left_out_company_is_sent(db_session, queue, mail):  # noqa: F811
    user_id, goal, product = await _founder(db_session, "stop@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    contact = await _contact(db_session, user_id, goal, product.id, run)
    await _written(db_session, user_id, goal, contact.person_id)
    await outreach_scheduling.schedule(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=contact.person_id,
        sequence_index=0,
        send_at=datetime.now(UTC) + timedelta(hours=2),
    )

    await _mark(db_session, user_id, goal, product.id)

    assert (await outreach_queue.list_scheduled(db_session, user_id=user_id)).items == []
    assert await left_out.is_left_out(
        db_session, user_id=user_id, goal_id=goal.id, person_id=contact.person_id
    )
    await settings_service.update_settings(
        db_session, user_id=user_id, sending_mode=SendingMode.automatic
    )
    outcome = await auto_service.consider_first_message(
        db_session, user_id=user_id, goal_id=goal.id, person_id=contact.person_id
    )
    assert outcome == "manual"


async def test_only_the_owner_can_leave_a_company_out(db_session, queue):  # noqa: F811
    _, goal, product = await _founder(db_session, "owner@founder.test")
    stranger = await make_user(db_session, "stranger@founder.test")

    with pytest.raises(AppError) as refused:
        await _mark(db_session, stranger, goal, product.id)

    assert refused.value.status_code == 404
