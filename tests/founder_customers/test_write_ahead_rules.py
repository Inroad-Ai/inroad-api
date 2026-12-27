"""The user's writing rules reach the founder's first message, written ahead or
not."""

from __future__ import annotations

import pytest

from app.db import settings as settings_db
from tests.founder_customers.test_write_ahead import (  # noqa: F401 - fixtures
    CUSTOMER,
    GOOD,
    FakeProvider,
    _ahead,
    _contact,
    _finished_run,
    _founder,
    _written,
    queue,
    ready,
    site,
)

pytestmark = pytest.mark.usefixtures("site")


async def test_a_message_written_under_other_rules_is_not_used(
    db_session,
    queue,  # noqa: F811
    ready,  # noqa: F811
):
    user_id, goal, product = await _founder(db_session, email="ahead-rules@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    await _ahead(db_session, user_id, goal, product.id, run, FakeProvider(GOOD))
    await settings_db.upsert_settings(
        db_session, user_id=user_id, values={"writing_rules": ["Never say hello twice"]}
    )
    out = await _contact(db_session, user_id, goal, product.id, run)

    provider, _ = await _written(db_session, user_id, goal, out.person_id, FakeProvider(GOOD))

    assert len(provider.prompts) == 1
    assert "Never say hello twice" in provider.prompts[0]


async def test_a_message_written_ahead_follows_the_rules_and_is_used(
    db_session,
    queue,  # noqa: F811
    ready,  # noqa: F811
):
    user_id, goal, product = await _founder(db_session, email="ahead-kept@founder.test")
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    await settings_db.upsert_settings(
        db_session, user_id=user_id, values={"writing_tone": "formal"}
    )
    ahead = FakeProvider(GOOD)
    await _ahead(db_session, user_id, goal, product.id, run, ahead)
    out = await _contact(db_session, user_id, goal, product.id, run)

    provider, _ = await _written(db_session, user_id, goal, out.person_id, FakeProvider(GOOD))

    assert "Write in a formal, polite way." in ahead.prompts[0]
    assert provider.prompts == []
