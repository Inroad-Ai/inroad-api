"""The worker opens the shared arq pool, so jobs and crons that queue work
(the pending-runs dispatcher, research and drafts) can use it."""

from __future__ import annotations

from app.core import arq_pool
from app.jobs.worker import WorkerSettings


async def test_worker_opens_and_closes_the_shared_pool(monkeypatch):
    class _Pool:
        closed = False

        async def aclose(self):
            self.closed = True

    pool = _Pool()

    async def create_pool(*args, **kwargs):
        return pool

    monkeypatch.setattr(arq_pool, "create_pool", create_pool)
    monkeypatch.setattr(arq_pool, "_pool", None)

    await WorkerSettings.on_startup({})
    assert arq_pool.get_arq_pool() is pool
    await WorkerSettings.on_shutdown({})
    assert pool.closed and arq_pool._pool is None
