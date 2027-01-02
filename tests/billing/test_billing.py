"""Free uses, credits, what Polar's events do, and who may attach files in Ask."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import io
import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import UploadFile
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.billing import credits, polar, routes, service
from app.billing import db as billing_db
from app.core.errors import AppError
from app.core.settings import settings
from app.db import pipeline_run as runs_db
from app.db import users as users_db
from app.main import app  # noqa: F401 - the routers only import after it
from app.models.billing import CreditCharge, CreditLot
from app.models.pipeline_run import PipelineRun
from app.routers import ask
from app.services import account_deletion, agent_runs, research_jobs

KEY = b"a made up key for these tests"


@pytest.fixture(autouse=True)
def billing_on(monkeypatch):
    for name, value in {
        "billing_enabled": True,
        "free_drafts": 5,
        "free_company_research": 3,
        "free_people_searches": 1,
        "credits_draft": 1,
        "credits_company_research": 5,
        "credits_people_search": 20,
        "pro_monthly_credits": 800,
        "pack_valid_days": 30,
        "ask_files_need_pro": True,
        "automatic_work_needs_plan": True,
        "free_ask_files": 0,
        "credits_ask_file": 2,
        "polar_access_token": SecretStr("test"),
        "polar_webhook_secret": SecretStr("whsec_" + base64.b64encode(KEY).decode()),
        "polar_product_pro": "prod-pro",
        "polar_product_pack_small": "prod-small",
        "polar_product_pack_large": "",
    }.items():
        monkeypatch.setattr(settings, name, value)


@pytest.fixture
def own_session(db_session, monkeypatch):
    """Code that opens its own session gets the test's."""

    @asynccontextmanager
    async def factory():
        yield db_session

    monkeypatch.setattr(credits, "async_session_factory", factory)


async def _user(db) -> UUID:
    return (await users_db.create_user(db, email=f"{uuid4()}@example.com")).id


def _order(user_id, *, order_id="order-1", **changes) -> dict:
    return {
        "id": order_id,
        "paid": True,
        "status": "paid",
        "billing_reason": "purchase",
        "net_amount": 1000,
        "refunded_amount": 0,
        "subscription_id": None,
        "subscription": None,
        "metadata": {"user_id": str(user_id), "item": "pack_small", "credits": 350},
    } | changes


def _subscription(user_id, *, polar_id="sub-1", status="active", **changes) -> dict:
    return {
        "id": polar_id,
        "customer_id": "customer-1",
        "status": status,
        "current_period_end": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
        "cancel_at_period_end": False,
        "metadata": {"user_id": str(user_id), "item": "pro", "credits": 800},
    } | changes


async def _send(db, kind, data, *, at: datetime | None = None) -> None:
    timestamp = (at or datetime.now(UTC)).isoformat()
    await service.handle_event(db, {"type": kind, "timestamp": timestamp, "data": data})


async def _balance(db, user_id) -> int:
    return (await service.overview(db, user_id=user_id)).balance


async def _use(db, user_id, action="people_search", ref=None) -> bool:
    return await credits.charge(db, user_id=user_id, action=action, ref=ref or str(uuid4()))


# --- paying for an action ---


async def test_free_uses_come_first_then_credits_then_a_refusal(db_session):
    user_id = await _user(db_session)
    await _use(db_session, user_id)
    with pytest.raises(AppError) as refused:
        await _use(db_session, user_id)
    assert (refused.value.status_code, refused.value.code) == (402, "out_of_credits")
    assert "1 free people searches" in refused.value.message

    await _send(db_session, "order.paid", _order(user_id))
    await _use(db_session, user_id)
    assert await _balance(db_session, user_id) == 330


async def test_one_ref_is_paid_for_once(db_session):
    user_id = await _user(db_session)
    assert await _use(db_session, user_id, ref="same") is True
    assert await _use(db_session, user_id, ref="same") is False


async def test_last_months_free_uses_do_not_count(db_session):
    user_id = await _user(db_session)
    await _use(db_session, user_id)
    used = await db_session.scalar(select(CreditCharge).where(CreditCharge.user_id == user_id))
    used.created_at = credits.month_start(datetime.now(UTC)) - timedelta(seconds=1)
    await db_session.commit()
    assert await _use(db_session, user_id) is True


async def test_credits_that_expire_soonest_go_first_and_expired_ones_are_gone(db_session):
    user_id = await _user(db_session)
    now = datetime.now(UTC)
    for order_id, amount, days in (("late", 30, 20), ("soon", 15, 2), ("gone", 500, -1)):
        await billing_db.add_lot(
            db_session,
            user_id=user_id,
            source="pack",
            order_id=order_id,
            credits=amount,
            expires_at=now + timedelta(days=days),
        )
    await _use(db_session, user_id)  # the free one
    await _use(db_session, user_id)
    left = {
        lot.order_id: lot.remaining
        for lot in await db_session.scalars(select(CreditLot).where(CreditLot.user_id == user_id))
    }
    assert left == {"late": 25, "soon": 0, "gone": 500}
    assert await _balance(db_session, user_id) == 25


async def test_billing_off_charges_nothing(db_session, monkeypatch):
    monkeypatch.setattr(settings, "billing_enabled", False)
    user_id = await _user(db_session)
    for _ in range(3):
        assert await _use(db_session, user_id) is False
    assert (await service.overview(db_session, user_id=user_id)).enabled is False


async def test_two_starts_at_once_cannot_both_take_the_last_use(test_database_url):
    engine = create_async_engine(test_database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            user_id = await _user(db)

        async def start() -> bool:
            async with AsyncSession(engine) as db:
                try:
                    await _use(db, user_id)
                except AppError:
                    return False
                await asyncio.sleep(0.05)
                await db.commit()
                return True

        try:
            assert sorted(await asyncio.gather(start(), start())) == [False, True]
        finally:
            async with AsyncSession(engine) as db:
                await users_db.delete_user(db, user_id=user_id)
    finally:
        await engine.dispose()


# --- runs ---


async def _run(db, user_id, kind="meet_people_find") -> PipelineRun:
    run_id = uuid4()
    await credits.charge_run(db, user_id=user_id, kind=kind, run_id=run_id)
    return await runs_db.create_pipeline_run(
        db, user_id=user_id, goal_id=None, kind=kind, run_id=run_id
    )


async def test_a_failed_run_gives_back_once_however_it_failed(db_session):
    user_id = await _user(db_session)
    await _use(db_session, user_id)
    await _send(db_session, "order.paid", _order(user_id))
    failed, swept = await _run(db_session, user_id), await _run(db_session, user_id)
    done = await _run(db_session, user_id)
    assert await _balance(db_session, user_id) == 290

    await runs_db.mark_finished(db_session, run_id=done.id, status="completed")
    await runs_db.mark_finished(db_session, run_id=failed.id, status="failed")
    swept.created_at = datetime.now(UTC) - timedelta(hours=2)
    await db_session.commit()
    await runs_db.fail_stale_runs(
        db_session,
        kind="meet_people_find",
        older_than=datetime.now(UTC) - timedelta(hours=1),
        error="late",
        error_code="run_expired",
    )
    assert await credits.return_failed(db_session) == 2
    assert await credits.return_failed(db_session) == 0
    assert await _balance(db_session, user_id) == 330


async def test_a_failed_free_run_can_be_tried_again_at_once(db_session):
    user_id = await _user(db_session)
    run = await _run(db_session, user_id)
    await runs_db.mark_finished(db_session, run_id=run.id, status="failed")
    await _run(db_session, user_id)


async def test_kinds_without_a_price_are_free(db_session):
    user_id = await _user(db_session)
    await _run(db_session, user_id, kind="career_arc_parse")
    assert (await service.overview(db_session, user_id=user_id)).recent == []


async def test_a_search_opened_for_agents_is_paid_for_too(db_session):
    from app.models.goal import Goal

    user_id = await _user(db_session)
    goal = Goal(user_id=user_id, journey="meet_people", title="Meet", intent={}, status="active")
    db_session.add(goal)
    await db_session.commit()
    quota = agent_runs.RateLimit("billing-test:user", limit=99, window_seconds=60)
    ids = {"user_id": user_id, "goal_id": goal.id, "kind": "meet_people_find", "quota": quota}
    run = await agent_runs.open_handed_off(db_session, **ids)
    await runs_db.mark_finished(db_session, run_id=run.id, status="completed")
    with pytest.raises(AppError) as refused:
        await agent_runs.open_handed_off(db_session, **ids)
    assert refused.value.code == "out_of_credits"


async def test_a_search_agents_plans_itself_is_paid_for_and_given_back(db_session, own_session):
    user_id, plan_id = await _user(db_session), uuid4()
    for journey in ("general", "meet_people", "meet_people"):  # the same plan twice, paid once
        await credits.charge_plan(db_session, user_id=user_id, journey=journey, plan_id=plan_id)
    with pytest.raises(AppError):
        await credits.charge_plan(
            db_session, user_id=user_id, journey="meet_people", plan_id=uuid4()
        )
    await credits.give_back_plan(user_id, plan_id)
    await credits.charge_plan(db_session, user_id=user_id, journey="meet_people", plan_id=uuid4())


async def test_setup_finishes_when_its_first_search_cannot_be_paid_for(db_session, monkeypatch):
    from app.services.onboarding import complete

    async def refused(*args, **kwargs):
        raise AppError("out_of_credits", "none left", status_code=402)

    monkeypatch.setattr(complete, "start_requested_run", refused)
    started = await complete._start_first_search(
        db_session, user_id=uuid4(), goal_id=uuid4(), journey="meet_people"
    )
    assert started is None


class FakeQueue:
    def __init__(self, job: object = "queued", there: int = 0):
        self.job, self.there = job, there

    async def exists(self, *keys) -> int:
        return self.there

    async def enqueue_job(self, *args, **kwargs):
        if isinstance(self.job, Exception):
            raise self.job
        return self.job

    def __getattr__(self, name):
        async def nothing(*args, **kwargs):
            return {}

        return nothing


async def test_research_is_paid_for_only_when_it_starts(db_session, own_session):
    user_id, goal_id = await _user(db_session), uuid4()

    async def start(queue, domain):
        await research_jobs.start(queue, user_id=user_id, goal_id=goal_id, domain=domain)

    async def used() -> int:
        actions = (await service.overview(db_session, user_id=user_id)).actions
        return next(a.free_used for a in actions if a.action == "company_research")

    await start(FakeQueue(there=1), "attached.example")
    assert await used() == 0
    with pytest.raises(OSError):
        await start(FakeQueue(job=OSError("queue down")), "down.example")
    assert await used() == 0
    await start(FakeQueue(job=None), "a.example")  # the same request at once queued it first
    await start(FakeQueue(), "a.example")
    assert await used() == 1  # one search, paid for once
    for domain in ("b.example", "c.example"):
        await start(FakeQueue(), domain)
    assert await used() == 3
    with pytest.raises(AppError):
        await start(FakeQueue(), "d.example")


async def test_work_inside_a_request_gives_back_when_it_fails(db_session, own_session):
    user_id = await _user(db_session)
    with pytest.raises(RuntimeError):
        async with credits.paid(user_id, "people_search"):
            raise RuntimeError("sourcing is down")
    async with credits.paid(user_id, "people_search"):
        pass
    with pytest.raises(AppError):
        async with credits.paid(user_id, "people_search"):
            pass


# --- what Polar tells us ---


async def test_a_pack_is_added_once_and_runs_out_after_its_days(db_session):
    user_id = await _user(db_session)
    for _ in range(2):
        await _send(db_session, "order.paid", _order(user_id))
    [lot] = (await service.overview(db_session, user_id=user_id)).lots
    assert lot.remaining == 350
    assert timedelta(days=29) < lot.expires_at - datetime.now(UTC) <= timedelta(days=30)


async def test_refunds_take_back_their_share_in_any_order(db_session):
    user_id = await _user(db_session)
    half = _order(user_id, status="partially_refunded", refunded_amount=500)
    # The refund arrives first, then the payment as it was before the refund.
    await _send(db_session, "order.refunded", half)
    await _send(db_session, "order.paid", _order(user_id))
    assert await _balance(db_session, user_id) == 175
    await _send(
        db_session, "order.refunded", _order(user_id, status="refunded", refunded_amount=1000)
    )
    await _send(db_session, "order.refunded", half)
    assert await _balance(db_session, user_id) == 0


async def test_refunding_spent_credits_is_owed_from_the_next_pack(db_session):
    user_id = await _user(db_session)
    await _use(db_session, user_id)
    await _send(db_session, "order.paid", _order(user_id))
    await _use(db_session, user_id)
    await _send(
        db_session, "order.refunded", _order(user_id, status="refunded", refunded_amount=1000)
    )
    assert await _balance(db_session, user_id) == 0
    await _send(db_session, "order.paid", _order(user_id, order_id="order-2"))
    assert await _balance(db_session, user_id) == 330


async def test_an_order_paid_in_full_by_a_discount_still_counts(db_session):
    user_id = await _user(db_session)
    await _send(db_session, "order.paid", _order(user_id, net_amount=0))
    assert await _balance(db_session, user_id) == 350


async def test_pro_gets_credits_for_each_paid_period_and_no_free_uses(db_session):
    user_id = await _user(db_session)
    subscription = _subscription(user_id)
    await _send(db_session, "subscription.updated", subscription)
    assert await _balance(db_session, user_id) == 0  # not paid yet
    first = _order(
        user_id,
        billing_reason="subscription_create",
        subscription_id="sub-1",
        subscription=subscription,
        metadata={},
    )
    renewal = first | {"id": "order-2", "billing_reason": "subscription_cycle"}
    failed = first | {"id": "order-3", "billing_reason": "subscription_cycle", "paid": False}
    for order in (first, first, renewal, failed):
        await _send(db_session, "order.paid", order)
    await _use(db_session, user_id)
    found = await service.overview(db_session, user_id=user_id)
    assert (found.pro, found.balance) == (True, 1580)
    assert {a.free_limit for a in found.actions} == {0}


@pytest.mark.parametrize("told_first", [True, False])
async def test_a_renewal_with_the_old_date_still_gives_usable_credits(db_session, told_first):
    """Told first: Polar's message about the new period came before the payment's."""
    user_id, now = await _user(db_session), datetime.now(UTC)
    old = _subscription(user_id, current_period_end=(now - timedelta(seconds=30)).isoformat())
    new = old | {"current_period_end": (now + timedelta(days=30)).isoformat()}
    await _send(db_session, "subscription.active", old)
    if told_first:
        await _send(db_session, "subscription.cycled", new)
    renewal = _order(
        user_id, billing_reason="subscription_cycle", subscription_id="sub-1", subscription=old
    )
    await _send(db_session, "order.paid", renewal)

    [lot] = (await service.overview(db_session, user_id=user_id)).lots
    assert lot.remaining == settings.pro_monthly_credits
    assert timedelta(days=29) < lot.expires_at - now < timedelta(days=32)


async def test_a_cancelled_pro_lasts_until_polar_ends_it(db_session):
    user_id = await _user(db_session)

    async def pro() -> bool:
        return (await service.overview(db_session, user_id=user_id)).pro

    assert await pro() is False
    now = datetime.now(UTC)
    leaving = _subscription(user_id, cancel_at_period_end=True)
    await _send(db_session, "subscription.updated", leaving, at=now)
    assert await pro() is True
    await _send(db_session, "subscription.updated", _subscription(user_id, status="past_due"))
    assert await pro() is True

    ended = _subscription(user_id, status="canceled")
    await _send(db_session, "subscription.revoked", ended, at=now + timedelta(days=1))
    # An older event that arrives late does not bring it back.
    await _send(db_session, "subscription.updated", leaving, at=now)
    assert await pro() is False


async def test_files_in_ask_need_pro_and_one_that_cannot_be_read_costs_nothing(
    db_session, own_session, monkeypatch
):
    user_id = await _user(db_session)
    monkeypatch.setattr(ask.agents_client, "available", lambda: True)
    answers: list = []

    async def read(redis, **kwargs):
        if isinstance(answers[-1], Exception):
            raise answers[-1]
        return answers[-1]

    monkeypatch.setattr(ask.ask_files, "read", read)

    async def attach():
        file = UploadFile(io.BytesIO(b"notes"), filename="notes.txt")
        return await ask.attach_file(file=file, user_id=user_id, redis=None)

    answers.append("read")
    await _send(db_session, "order.paid", _order(user_id))
    with pytest.raises(AppError) as refused:
        await attach()  # a pack does not unlock it
    assert (refused.value.status_code, refused.value.code) == (402, "pro_required")

    await _send(db_session, "subscription.updated", _subscription(user_id))
    assert await attach() == "read"
    assert await _balance(db_session, user_id) == 348
    answers.append(AppError("ask_file_unreadable", "damaged", status_code=422))
    with pytest.raises(AppError):
        await attach()
    assert await _balance(db_session, user_id) == 348

    # Priced at nothing it is still part of Pro, and with the rule off any credits will do.
    answers.append("read")
    monkeypatch.setattr(settings, "credits_ask_file", 0)
    assert await attach() == "read"
    await _send(db_session, "subscription.revoked", _subscription(user_id, status="canceled"))
    with pytest.raises(AppError):
        await attach()
    monkeypatch.setattr(settings, "credits_ask_file", 2)
    monkeypatch.setattr(settings, "ask_files_need_pro", False)
    assert await attach() == "read"
    assert await _balance(db_session, user_id) == 346


async def test_only_people_with_pro_or_credits_get_automatic_work(db_session, monkeypatch):
    free, pack, used_up, expired, pro, ended = [await _user(db_session) for _ in range(6)]
    for user_id in (pack, used_up, expired):
        await _send(db_session, "order.paid", _order(user_id, order_id=f"o-{user_id}"))
    for user_id in (pro, ended):
        subscription = _subscription(user_id, polar_id=f"s-{user_id}")
        await _send(db_session, "subscription.active", subscription)
    await _send(db_session, "subscription.revoked", subscription | {"status": "canceled"})
    lots = {lot.user_id: lot for lot in await db_session.scalars(select(CreditLot))}
    lots[used_up].remaining = 0
    lots[expired].expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.flush()

    everyone = [free, pack, used_up, expired, pro, ended]
    assert await credits.may_work_automatically(db_session, everyone) == {pack, pro}
    for user_id in everyone:  # what the screen says is what the jobs do
        shown = await service.overview(db_session, user_id=user_id)
        assert shown.automatic_work_paused == (user_id not in (pack, pro))

    for name in ("automatic_work_needs_plan", "billing_enabled"):
        monkeypatch.setattr(settings, name, False)
        assert await credits.may_work_automatically(db_session, everyone) == set(everyone)
        monkeypatch.setattr(settings, name, True)


async def test_an_old_subscription_ending_leaves_the_new_one(db_session):
    user_id = await _user(db_session)
    await _send(db_session, "subscription.updated", _subscription(user_id, polar_id="new"))
    await _send(
        db_session,
        "subscription.revoked",
        _subscription(user_id, polar_id="old", status="canceled"),
    )
    assert (await service.overview(db_session, user_id=user_id)).pro is True


@pytest.mark.parametrize("metadata", [{}, {"user_id": "nobody"}, {"user_id": str(uuid4())}])
async def test_events_about_nobody_here_are_accepted(db_session, metadata):
    await _send(db_session, "order.paid", _order(uuid4(), metadata=metadata))
    await _send(db_session, "benefit.created", {"id": "x"})


# --- the signature ---


def _headers(body: bytes, *, key=KEY, at=None) -> dict[str, str]:
    stamp = str(int(at or time.time()))
    digest = hmac.new(key, b"evt." + stamp.encode() + b"." + body, hashlib.sha256).digest()
    return {
        "webhook-id": "evt",
        "webhook-timestamp": stamp,
        "webhook-signature": "v1,other v1," + base64.b64encode(digest).decode(),
    }


def test_only_polars_own_signature_is_accepted(monkeypatch):
    body = b'{"type":"order.paid"}'
    assert polar.is_signed(body, _headers(body))
    assert not polar.is_signed(body + b" ", _headers(body))
    assert not polar.is_signed(body, _headers(body, key=b"someone else"))
    assert not polar.is_signed(body, _headers(body, at=time.time() - 3600))
    assert not polar.is_signed(body, {})
    # The Polar CLI's secret is the key itself, not an encoded one.
    monkeypatch.setattr(settings, "polar_webhook_secret", SecretStr("local-secret"))
    assert polar.is_signed(body, _headers(body, key=b"local-secret"))
    assert not polar.is_signed(body, _headers(body))
    for empty in ("", "whsec_"):
        monkeypatch.setattr(settings, "polar_webhook_secret", SecretStr(empty))
        assert not polar.is_signed(body, _headers(body, key=b""))


async def test_an_unsigned_webhook_changes_nothing(db_session):
    user_id = await _user(db_session)
    body = json.dumps({"type": "order.paid", "data": _order(user_id)}).encode()

    class Request:
        def __init__(self, headers):
            self.headers = headers

        async def body(self):
            return body

    with pytest.raises(AppError) as refused:
        await routes.polar_webhook(Request({}), db_session)
    assert refused.value.status_code == 403
    assert await _balance(db_session, user_id) == 0
    await routes.polar_webhook(Request(_headers(body)), db_session)
    assert await _balance(db_session, user_id) == 350


# --- calls to Polar ---


@pytest.fixture
def polar_calls(monkeypatch):
    calls: list[httpx.Request] = []
    answers = {"status": None}

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if answers["status"]:
            return httpx.Response(answers["status"], json={"error": "ServerError"})
        if request.method == "DELETE":
            return httpx.Response(200, json={})
        return httpx.Response(
            201, json={"url": "https://polar.example/c", "customer_portal_url": "https://p.example"}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(polar, "get_client", lambda: client)
    return calls, answers


async def test_checkout_sends_the_price_from_settings_and_who_is_buying(
    db_session, polar_calls, monkeypatch
):
    monkeypatch.setattr(settings, "pack_small_price_cents", 1234)
    user_id = await _user(db_session)
    url = await service.start_checkout(
        db_session, user_id=user_id, item="pack_small", ip="127.0.0.1"
    )
    assert url == "https://polar.example/c"
    [request] = polar_calls[0]
    sent = json.loads(request.content)
    assert request.url.host == "sandbox-api.polar.sh"
    assert sent["prices"]["prod-small"][0]["price_amount"] == 1234
    assert sent["metadata"]["user_id"] == str(user_id)
    assert "customer_ip_address" not in sent


async def test_pro_cannot_be_bought_twice_and_packs_still_can(db_session, polar_calls):
    user_id = await _user(db_session)
    await _send(db_session, "subscription.updated", _subscription(user_id))
    with pytest.raises(AppError) as refused:
        await service.start_checkout(db_session, user_id=user_id, item="pro", ip="")
    assert refused.value.code == "already_pro"
    await service.start_checkout(db_session, user_id=user_id, item="pack_small", ip="")


async def test_a_product_that_is_not_set_up_cannot_be_bought(db_session, polar_calls):
    user_id = await _user(db_session)
    with pytest.raises(AppError) as refused:
        await service.start_checkout(db_session, user_id=user_id, item="pack_large", ip="")
    assert refused.value.status_code == 503


async def test_deleting_an_account_ends_its_subscription_first(db_session, polar_calls):
    calls, answers = polar_calls
    user = await users_db.create_user(db_session, email=f"{uuid4()}@example.com")
    # Not Pro while paused, but Polar could charge it again.
    await _send(db_session, "subscription.updated", _subscription(user.id, status="paused"))

    async def delete():
        await account_deletion.delete_account(
            db_session, user_id=user.id, email=user.email, password=None
        )

    answers["status"] = 500
    with pytest.raises(AppError):
        await delete()
    assert await users_db.get_user_by_id(db_session, user_id=user.id) is not None

    answers["status"] = None
    await delete()
    assert (calls[-1].method, calls[-1].url.path) == ("DELETE", "/v1/subscriptions/sub-1")
    assert await users_db.get_user_by_id(db_session, user_id=user.id) is None
