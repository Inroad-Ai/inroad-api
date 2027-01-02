"""Ask Introlee reads founder customers with where their email stands, never the address."""

from __future__ import annotations

from app.services import agent_results
from tests.founder_customers.test_outreach import (
    CUSTOMER,
    _contact,
    _finished_run,
    _founder,
    _written,
    queue,  # noqa: F401 - fixture
    site,  # noqa: F401 - fixture
)


async def test_results_say_where_each_email_stands(db_session, queue):  # noqa: F811
    user_id, goal, product = await _founder(db_session, "ask@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])

    before = await agent_results.results(db_session, user_id=user_id, goal_id=goal.id)
    assert before.items[0].email_status is None

    contact = await _contact(db_session, user_id, goal, product.id, run)
    await _written(db_session, user_id, goal, contact.person_id)
    after = await agent_results.results(db_session, user_id=user_id, goal_id=goal.id)

    assert after.items[0].email_status == "written, waiting for the founder to send"
    assert after.items[0].email_subject
    assert "@" not in after.model_dump_json()
