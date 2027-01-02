"""Durable sourcing-backed research (services/research_jobs.py): the API
worker does the research and the save; any stream, including one opened by a
new API process after a restart, replays the progress to its terminal event.
Redis is an in-memory fake; sourcing and the database are stubbed."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from arq.constants import job_key_prefix

from app.core.settings import settings
from app.routers import companies
from app.schemas.dossier import CompanyDossier
from app.services import research_jobs as rj

pytestmark = pytest.mark.asyncio

GOAL = uuid4()


class FakeRedis:
    def __init__(self):
        self.jobs: dict[str, tuple] = {}
        self.lists: dict[str, list[str]] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def enqueue_job(self, name, *args, _job_id=None):
        if _job_id in self.jobs:
            return None  # arq: a job with this id is queued, running or has a result
        self.jobs[_job_id] = (name, args)
        return SimpleNamespace(job_id=_job_id)

    async def exists(self, *keys):
        return sum(key.removeprefix(job_key_prefix) in self.jobs for key in keys)

    async def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)

    async def lrange(self, key, start, end):
        return self.lists.get(key, [])[start:]

    async def expire(self, key, ttl):
        return True

    async def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def delete(self, key):
        self.hashes.pop(key, None)

    async def zadd(self, key, mapping):
        self.recent = {**getattr(self, "recent", {}), **mapping}

    async def zremrangebyrank(self, key, start, end):
        return 0

    async def zrevrange(self, key, start, end):
        recent = getattr(self, "recent", {})
        return sorted(recent, key=recent.get, reverse=True)[start : end + 1]


class FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None


@pytest.fixture
def stubs(monkeypatch):
    saved: list[tuple] = []
    calls: list[dict] = []

    async def fake_research(domain, *, on_progress, refresh, request_id, on_run):
        calls.append({"domain": domain, "refresh": refresh, "request_id": request_id})
        await on_run("sourcing-run-1")
        on_progress({"type": "source", "source": "homepage", "status": "done"})
        on_progress({"type": "phase", "phase": "creating_brief"})
        return CompanyDossier(domain=domain, research_backend="sourcing")

    async def fake_save(_db, *, user_id, goal_id, dossier):
        saved.append((user_id, dossier.domain))
        return SimpleNamespace(id=f"company-of-{user_id}")

    monkeypatch.setattr(rj, "research_via_sourcing", fake_research)
    monkeypatch.setattr(rj, "async_session_factory", FakeSession)
    monkeypatch.setattr(rj.companies_service, "save_research_result", fake_save)
    return SimpleNamespace(saved=saved, calls=calls)


async def _run_job(redis: FakeRedis, job_id: str) -> None:
    name, args = redis.jobs[job_id]
    assert name == rj.JOB_NAME
    await rj.complete_company_research({"redis": redis}, *args)


async def _collect(redis, ticket):
    return [event async for event in rj.follow(redis, ticket, poll=0) if event is not None]


async def test_the_worker_saves_and_any_stream_replays_to_completion(stubs):
    redis, user = FakeRedis(), uuid4()
    ticket = await rj.start(redis, user_id=user, domain="acme.com", goal_id=GOAL)
    assert ticket.created
    await _run_job(redis, rj.job_id(user, GOAL, "acme.com", ticket.request_id))

    events = await _collect(redis, ticket)
    assert events[0] == {"type": "phase", "phase": "gathering"}
    assert events[-2:] == [
        {"type": "phase", "phase": "saving"},
        {"type": "complete", "company_id": f"company-of-{user}"},
    ]
    assert stubs.saved == [(user, "acme.com")]

    # A new API process (after a restart) re-attaches: no second job, same end.
    again = await rj.start(redis, user_id=user, domain="acme.com", goal_id=GOAL)
    assert not again.created and again.request_id == ticket.request_id
    assert (await _collect(redis, again))[-1]["type"] == "complete"
    assert len(redis.jobs) == 1
    assert len(stubs.saved) == 1

    state = await rj.status(redis, user_id=user, domain="acme.com", goal_id=GOAL)
    assert state["status"] == "complete"
    assert state["sourcing_run_id"] == "sourcing-run-1"
    assert state["company_id"] == f"company-of-{user}"


async def test_users_never_share_progress_or_results(stubs):
    redis, alice, bob = FakeRedis(), uuid4(), uuid4()
    a = await rj.start(redis, user_id=alice, domain="acme.com", goal_id=GOAL)
    b = await rj.start(redis, user_id=bob, domain="acme.com", goal_id=GOAL)
    assert a.created and b.created and a.events_key != b.events_key
    await _run_job(redis, rj.job_id(alice, GOAL, "acme.com", a.request_id))

    state = await rj.status(redis, user_id=bob, domain="acme.com", goal_id=GOAL)
    assert state is not None and state.pop("started_at")
    assert state == {"status": "queued", "request_id": b.request_id}
    assert stubs.saved == [(alice, "acme.com")]
    # Shared public research: both jobs ask sourcing under the same request id.
    await _run_job(redis, rj.job_id(bob, GOAL, "acme.com", b.request_id))
    assert {c["request_id"] for c in stubs.calls} == {a.request_id}


async def test_a_forced_refresh_is_its_own_job(stubs):
    redis, user = FakeRedis(), uuid4()
    normal = await rj.start(redis, user_id=user, domain="acme.com", goal_id=GOAL)
    fresh = await rj.start(redis, user_id=user, domain="acme.com", refresh=True, goal_id=GOAL)
    assert fresh.created and fresh.request_id != normal.request_id
    assert ":refresh:" in fresh.request_id
    await _run_job(redis, rj.job_id(user, GOAL, "acme.com", fresh.request_id))
    assert stubs.calls[0]["refresh"] is True


async def test_a_reconnect_after_the_request_bucket_rolls_over_reattaches(stubs, monkeypatch):
    redis, user = FakeRedis(), uuid4()
    ticket = await rj.start(redis, user_id=user, domain="acme.com", goal_id=GOAL)
    # The next hour's request id would be different; the active job's wins.
    monkeypatch.setattr(rj, "request_id_for", lambda domain, refresh=False: "next-bucket")
    again = await rj.start(redis, user_id=user, domain="acme.com", goal_id=GOAL)
    assert not again.created and again.request_id == ticket.request_id
    assert len(redis.jobs) == 1


async def test_a_cancelled_job_still_ends_the_stream(stubs, monkeypatch):
    async def cancelled(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(rj, "research_via_sourcing", cancelled)
    redis, user = FakeRedis(), uuid4()
    ticket = await rj.start(redis, user_id=user, domain="acme.com", goal_id=GOAL)
    with pytest.raises(asyncio.CancelledError):
        await _run_job(redis, rj.job_id(user, GOAL, "acme.com", ticket.request_id))
    events = await _collect(redis, ticket)
    assert events[-1] == {"type": "error", "message": "Research could not complete."}
    assert (await rj.status(redis, user_id=user, domain="acme.com", goal_id=GOAL))[
        "status"
    ] == "failed"


async def test_the_worker_outlasts_a_full_research_wait():
    from app.jobs.worker import WorkerSettings

    assert WorkerSettings.job_timeout > settings.sourcing_research_timeout_seconds + 180


async def test_a_failure_is_a_terminal_event_not_a_hang(stubs, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise RuntimeError("sourcing said no")

    monkeypatch.setattr(rj, "research_via_sourcing", broken)
    redis, user = FakeRedis(), uuid4()
    ticket = await rj.start(redis, user_id=user, domain="acme.com", goal_id=GOAL)
    await _run_job(redis, rj.job_id(user, GOAL, "acme.com", ticket.request_id))
    events = await _collect(redis, ticket)
    assert events[-1] == {"type": "error", "message": "Research could not complete."}
    assert "sourcing said no" not in json.dumps(events)
    assert (await rj.status(redis, user_id=user, domain="acme.com", goal_id=GOAL))[
        "status"
    ] == "failed"
    assert stubs.saved == []


async def test_the_stream_route_hands_research_to_the_worker(stubs, monkeypatch):
    redis, user = FakeRedis(), uuid4()
    monkeypatch.setattr(settings, "research_backend", "sourcing")
    monkeypatch.setattr(settings, "research_orchestration", "job")
    monkeypatch.setattr(companies, "get_arq_pool", lambda: redis)

    async def finish_soon(*_args, **_kwargs):
        # The worker runs the job while the stream is following.
        for job_id in list(redis.jobs):
            await _run_job(redis, job_id)

    monkeypatch.setattr(rj.asyncio, "sleep", finish_soon)
    response = await companies.stream_research_domain(
        domain="https://www.Acme.com/about",
        refresh=False,
        user_id=user,
        goal_id=GOAL,
        provider=None,
    )
    frames = [frame async for frame in response.body_iterator]
    events = [json.loads(f.removeprefix("data: ")) for f in frames if f.startswith("data: ")]
    assert events[0] == {"type": "phase", "phase": "verified"}
    assert events[-1] == {"type": "complete", "company_id": f"company-of-{user}"}
    assert stubs.saved == [(user, "acme.com")]
