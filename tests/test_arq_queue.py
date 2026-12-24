"""Which arq queue this service enqueues to and consumes from. It has to
differ from inroad-sourcing's, or a worker on a shared Redis takes the other
service's jobs and fails them as unknown functions."""

from __future__ import annotations

import pytest

from app.core import arq_pool
from app.core.settings import Settings, settings
from app.jobs.worker import WorkerSettings

pytestmark = pytest.mark.asyncio


async def test_the_default_queue_is_unchanged_for_deployed_instances(monkeypatch):
    monkeypatch.delenv("INROAD_ARQ_QUEUE_NAME", raising=False)
    assert Settings(_env_file=None).arq_queue_name == "arq:queue"


async def test_the_queue_name_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("INROAD_ARQ_QUEUE_NAME", "arq:inroad-api")
    assert Settings(_env_file=None).arq_queue_name == "arq:inroad-api"


async def test_the_worker_consumes_the_configured_queue():
    assert WorkerSettings.queue_name == settings.arq_queue_name


async def test_the_enqueue_pool_targets_the_configured_queue(monkeypatch):
    seen = {}

    class FakePool:
        async def aclose(self):
            pass

    async def fake_create_pool(redis_settings, **kwargs):
        seen.update(kwargs)
        return FakePool()

    monkeypatch.setattr(arq_pool, "create_pool", fake_create_pool)
    monkeypatch.setattr(settings, "arq_queue_name", "arq:inroad-api")

    await arq_pool.startup_arq_pool()
    await arq_pool.shutdown_arq_pool()

    assert seen["default_queue_name"] == "arq:inroad-api"


def test_cron_hours_are_utc_whatever_the_machine_clock():
    from datetime import UTC

    from app.jobs.worker import WorkerSettings

    # INROAD_AGENTS_DAILY_REVIEW_HOUR_UTC is an hour in UTC; arq uses the system zone otherwise.
    assert WorkerSettings.timezone is UTC
