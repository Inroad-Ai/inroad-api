from __future__ import annotations

import asyncio

import pytest

from app.jobs.locks import JobLockUnavailable, job_lock


class Redis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expiry: dict[str, int] = {}

    async def set(self, key: str, value: str, *, nx: bool, px: int) -> bool:
        assert nx
        if key in self.values:
            return False
        self.values[key] = value
        self.expiry[key] = px
        return True

    async def eval(self, script: str, numkeys: int, key: str, token: str) -> int:
        assert numkeys == 1
        if self.values.get(key) == token:
            del self.values[key]
            return 1
        return 0


async def test_lock_excludes_overlap_and_releases_after_failure() -> None:
    redis = Redis()
    with pytest.raises(ValueError):
        async with job_lock(redis, "tick", 60) as acquired:
            assert acquired
            assert redis.expiry["tick"] == 90_000
            async with job_lock(redis, "tick", 60) as overlap:
                assert not overlap
            raise ValueError("stop")
    assert redis.values == {}


async def test_expired_owner_cannot_release_new_owners_lock() -> None:
    redis = Redis()
    async with job_lock(redis, "tick", 60) as acquired:
        assert acquired
        redis.values["tick"] = "new-owner"
    assert redis.values["tick"] == "new-owner"


async def test_cancellation_releases_owned_lock() -> None:
    redis = Redis()
    started = asyncio.Event()

    async def work() -> None:
        async with job_lock(redis, "tick", 60):
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(work())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert redis.values == {}


async def test_redis_acquisition_failure_never_runs_the_body() -> None:
    from redis.exceptions import ConnectionError

    class Broken(Redis):
        async def set(self, *args, **kwargs):
            raise ConnectionError("unavailable")

    with pytest.raises(JobLockUnavailable, match="Job ownership could not be checked"):
        async with job_lock(Broken(), "tick", 60):
            pytest.fail("Work must not start without the lease")


async def test_redis_release_failure_does_not_retry_completed_work(caplog) -> None:
    from redis.exceptions import ConnectionError

    class Broken(Redis):
        async def eval(self, *args, **kwargs):
            raise ConnectionError("secret-provider-error-text")

    async with job_lock(Broken(), "tick", 60) as acquired:
        assert acquired
    assert "release unavailable" in caplog.text
    assert "secret-provider-error-text" not in caplog.text
