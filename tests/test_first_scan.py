"""The first scan starts on the server when a profile is first saved, and the
person gets one email when it has researched companies for them."""

from __future__ import annotations

import pytest

from app.core.settings import settings
from app.db import companies as companies_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.goals import dispatch
from app.routers import profile as profile_router
from app.schemas.profile import ProfileUpsert, WorkPreferenceOption
from app.services import email as email_service
from app.services import match_ready_email
from app.services import pipeline_runs as pipeline_runs_service
from tests.goal_helpers import goal_for, goal_id_for
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


class FakePool:
    def __init__(self) -> None:
        self.enqueued: list[tuple] = []

    async def enqueue_job(self, function: str, *args) -> None:
        self.enqueued.append((function, args))


def _body() -> ProfileUpsert:
    return ProfileUpsert(
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.com",
        phone="+1 555 0100",
        work_preference=[WorkPreferenceOption.remote],
        target_roles=["Backend Engineer"],
    )


async def test_first_save_starts_a_scan_and_a_second_save_does_not(db_session, monkeypatch):
    pool = FakePool()
    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: pool)
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: pool)
    user = await make_user(db_session, "first@example.com")
    await goal_id_for(db_session, user)

    await profile_router.put_profile(_body(), user_id=user, db=db_session)
    assert [name for name, _ in pool.enqueued] == ["match_companies"]

    # A later edit never starts a scan, and a browser start reuses the first.
    await profile_router.put_profile(_body(), user_id=user, db=db_session)
    assert len(pool.enqueued) == 1


async def test_a_queue_outage_never_fails_the_save(db_session, monkeypatch):
    class Down:
        async def enqueue_job(self, *_a):
            raise OSError("redis down")

    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: Down())
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: Down())
    user = await make_user(db_session, "down@example.com")

    out = await profile_router.put_profile(_body(), user_id=user, db=db_session)

    assert out.first_name == "Ada"


async def test_the_switch_turns_the_server_start_off(db_session, monkeypatch):
    pool = FakePool()
    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: pool)
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: pool)
    monkeypatch.setattr(settings, "match_start_on_profile_save", False)
    user = await make_user(db_session, "off@example.com")
    await goal_id_for(db_session, user)

    await profile_router.put_profile(_body(), user_id=user, db=db_session)

    assert pool.enqueued == []


async def _company(db, user, domain):
    company = await companies_db.upsert_company(
        db, user_id=user, domain=domain, values={}, goal_id=await goal_id_for(db, user)
    )
    await db.commit()
    return company.id


async def _run_with_matches(db, user, saved):
    run = await pipeline_run_db.create_pipeline_run(
        db, user_id=user, goal_id=(await goal_for(db, user)).id, kind="company_match"
    )
    step = await pipeline_step_db.start_step(db, pipeline_run_id=run.id, step_name="save_matches")
    await pipeline_step_db.finish_step(
        db,
        step_id=step.id,
        status="succeeded",
        output={"saved_company_ids": [str(i) for i in saved]},
    )
    await pipeline_run_db.mark_finished(db, run_id=run.id, status="completed")
    return run.id


async def test_first_scan_sends_one_email_and_a_later_scan_does_not(db_session, monkeypatch):
    sent: list[dict] = []

    async def fake_send(*, to, subject, body):
        sent.append({"to": to, "subject": subject, "body": body})

    monkeypatch.setattr(email_service, "send_email", fake_send)
    user = await make_user(db_session, "ready@example.com")
    company = await _company(db_session, user, "acme.com")

    first = await _run_with_matches(db_session, user, [company])
    assert await match_ready_email.send_if_first(
        db_session,
        user_id=user,
        goal_id=(await goal_for(db_session, user)).id,
        run_id=first,
        ready=[company],
    )
    assert sent[0]["to"] == "ready@example.com"
    assert "acme.com" in sent[0]["body"]

    second = await _run_with_matches(db_session, user, [company])
    assert not await match_ready_email.send_if_first(
        db_session,
        user_id=user,
        goal_id=(await goal_for(db_session, user)).id,
        run_id=second,
        ready=[company],
    )
    assert len(sent) == 1


async def test_no_email_when_nothing_was_researched(db_session, monkeypatch):
    async def fail(**_k):
        raise AssertionError("must not send")

    monkeypatch.setattr(email_service, "send_email", fail)
    user = await make_user(db_session, "none@example.com")
    run = await _run_with_matches(db_session, user, [])

    assert not await match_ready_email.send_if_first(
        db_session,
        user_id=user,
        goal_id=(await goal_for(db_session, user)).id,
        run_id=run,
        ready=[],
    )
