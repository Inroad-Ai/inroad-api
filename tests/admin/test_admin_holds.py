"""What a disabled account or a staff pause stops in the product, and that nothing
is held when staff did nothing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.admin_panel.models import OutreachPause
from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.security import hash_password
from app.db import pipeline_run as pipeline_run_db
from app.db import users as users_db
from app.db.session import get_db
from app.goals import runs as goal_runs
from app.journeys.founder import reply_schedule
from app.main import app as main_app
from app.models.admin_user import AdminUser
from app.models.user import User
from app.pipelines.founder_customers.db import founder_scheduled_replies as scheduled_db
from app.routers import companies
from app.services import agent_runs, agent_sending, auth, outreach_scheduling, pipeline_runs
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner
from tests.test_outreach_scheduling import _drafted, _row, _schedule, _soon


async def _disable(db, user_id: UUID) -> None:
    await db.execute(update(User).where(User.id == user_id).values(disabled_at=datetime.now(UTC)))


async def _pause(db, user_id: UUID | None) -> OutreachPause:
    staff = AdminUser(email="staff@example.test", name="Staff", role="owner")
    db.add(staff)
    await db.flush()
    row = OutreachPause(
        user_id=user_id,
        reason="operations",
        created_by=staff.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(row)
    await db.flush()
    return row


@pytest.mark.parametrize("everyone", [True, False])
async def test_a_pause_holds_a_scheduled_email_and_lifting_it_sends(db_session, mail, everyone):
    owner = await _owner(db_session, "held@example.test")
    goal_id, person_id = await _drafted(db_session, owner, "held.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when)
    pause = await _pause(db_session, None if everyone else owner)
    now = when + timedelta(minutes=1)

    assert not await outreach_scheduling.send_due(db_session, user_id=owner, now=now)
    row = await _row(db_session, person_id)
    assert (mail, row.scheduled_for, row.send_error) == ([], when, None)

    pause.lifted_at = datetime.now(UTC)
    await db_session.flush()
    assert await outreach_scheduling.send_due(db_session, user_id=owner, now=now)
    assert len(mail) == 1


@pytest.mark.parametrize("hold", [_disable, _pause])
async def test_no_send_path_gets_around_a_hold(db_session, mail, hold):
    owner = await _owner(db_session, "direct@example.test")
    goal_id, person_id = await _drafted(db_session, owner, "direct.com")
    await hold(db_session, owner)
    with pytest.raises(AppError) as refused:
        await agent_sending.send_approved(
            db_session,
            user_id=owner,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=0,
            subject="Hi",
            body="Hello",
        )
    assert refused.value.code == "sending_on_hold"
    assert mail == []


async def test_a_hold_leaves_a_founders_scheduled_reply_alone(db_session, monkeypatch):
    owner = await _owner(db_session, "reply@example.test")
    await _pause(db_session, owner)

    async def never(*args, **kwargs):
        raise AssertionError("a held reply was touched")

    monkeypatch.setattr(scheduled_db, "next_due", never)
    assert not await reply_schedule.send_due(db_session, user_id=owner)


async def test_a_disabled_account_cannot_sign_in_or_keep_a_session(db_session):
    user = User(
        email="off@example.test",
        hashed_password=hash_password("right password"),
        email_verified_at=datetime.now(UTC),
    )
    db_session.add(user)
    await db_session.flush()
    tokens = await auth.login(db_session, email=user.email, password="right password")
    user.disabled_at = datetime.now(UTC)
    await db_session.flush()

    for attempt, code in (
        (auth.login(db_session, email=user.email, password="right password"), "account_disabled"),
        # A wrong password must not reveal that the account exists.
        (auth.login(db_session, email=user.email, password="wrong"), "invalid_credentials"),
        (auth.refresh(db_session, refresh_token=tokens.refresh_token), "account_disabled"),
        (
            auth.change_password(
                db_session,
                user_id=user.id,
                current_password="right password",
                new_password="another password",
            ),
            "account_disabled",
        ),
    ):
        with pytest.raises(AppError) as refused:
            await attempt
        assert refused.value.code == code


async def test_background_work_skips_a_disabled_account(db_session):
    active = await _owner(db_session, "on@example.test")
    off = await _owner(db_session, "off2@example.test")
    now = datetime.now(UTC)
    for user_id in (active, off):
        await users_db.create_refresh_token(
            db_session,
            user_id=user_id,
            token_hash=f"hash-{user_id}",
            expires_at=now + timedelta(days=1),
        )
        await pipeline_run_db.create_pipeline_run(
            db_session,
            user_id=user_id,
            goal_id=await goal_id_for(db_session, user_id),
            kind="company_match",
        )
    await _disable(db_session, off)

    recent = await users_db.users_signed_in_since(db_session, since=now - timedelta(days=1))
    waiting = await pipeline_run_db.list_waiting_runs(db_session, limit=200)
    assert (active in recent, off in recent) == (True, False)
    assert {run.user_id for run in waiting} >= {active}
    assert off not in {run.user_id for run in waiting}


async def test_a_disabled_account_starts_no_new_run(db_session):
    """An access token outlives the disabling by a few minutes, so every place
    that creates a run checks."""
    owner = await _owner(db_session, "norun@example.test")
    goal_id = await goal_id_for(db_session, owner)
    await _disable(db_session, owner)

    for attempt in (
        goal_runs.start_goal_run(db_session, user_id=owner, goal_id=goal_id, kind="company_match"),
        pipeline_runs.start_run(db_session, user_id=owner, kind="any", job_name="never"),
        agent_runs.open_handed_off(
            db_session, user_id=owner, goal_id=goal_id, kind="company_match", quota=None
        ),
    ):
        with pytest.raises(AppError) as refused:
            await attempt
        assert refused.value.code == "account_disabled"
    assert await pipeline_run_db.count_in_flight(db_session, user_id=owner) == 0


async def test_a_disabled_account_starts_no_research(db_session):
    owner = await _owner(db_session, "noresearch@example.test")
    await goal_id_for(db_session, owner)
    await _disable(db_session, owner)
    app = FastAPI(exception_handlers=main_app.exception_handlers)
    app.include_router(companies.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[require_user_id] = lambda: owner
    prefix = companies.router.prefix

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for path, body in (
            ("/research?domain=acme.com", None),
            ("/research/stream?domain=acme.com", None),
            ("/research-batch", {"domains": ["acme.com"]}),
        ):
            answer = await client.post(prefix + path, json=body)
            assert answer.status_code == 403
            assert answer.json()["error"]["code"] == "account_disabled"
