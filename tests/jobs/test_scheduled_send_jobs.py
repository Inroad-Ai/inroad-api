from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.jobs import send_founder_replies, send_scheduled
from tests.jobs.test_job_locks import Redis


@pytest.mark.parametrize("module", [send_scheduled, send_founder_replies])
async def test_send_dispatch_uses_a_fresh_job_id_for_every_tick(monkeypatch, module) -> None:
    user = uuid4()
    calls = []

    async def users_due(db):
        return [user]

    class Queue:
        async def enqueue_job(self, *args, **kwargs):
            calls.append((args, kwargs))
            return object()

    service = getattr(module, "outreach_scheduling", None) or module.reply_schedule
    monkeypatch.setattr(service, "users_due", users_due)
    monkeypatch.setattr(module, "get_arq_pool", Queue)
    assert await module.fan_out(None) == 1
    assert await module.fan_out(None) == 1
    assert calls[0][1]["_job_id"] != calls[1][1]["_job_id"]
    assert str(user) in calls[0][1]["_job_id"]


@pytest.mark.parametrize("module", [send_scheduled, send_founder_replies])
async def test_duplicate_send_worker_never_opens_a_second_session(monkeypatch, module) -> None:
    user = uuid4()
    redis = Redis()
    attempts = []
    name = "send_user_due_job" if module is send_scheduled else "send_founder_reply_job"
    key = f"scheduled-send:{name}:{user}"
    redis.values[key] = "other-live-worker"

    @asynccontextmanager
    async def session():
        attempts.append(True)
        yield SimpleNamespace()

    monkeypatch.setattr(module, "async_session_factory", session)
    assert await getattr(module, name)({"redis": redis}, str(user)) is False
    assert attempts == []
