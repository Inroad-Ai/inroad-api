"""POST /companies/research-batch: one research job per saved company."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.settings import settings
from app.models.company import Company
from app.routers import companies
from app.schemas.company import CompanyOut, ResearchBatchIn
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


class FakeRedis:
    def __init__(self):
        self.jobs: list[tuple] = []
        self.hashes: dict[str, dict[str, str]] = {}

    async def exists(self, *keys):
        return 0

    async def enqueue_job(self, name, *args, _job_id=None):
        self.jobs.append((name, args))
        return SimpleNamespace(job_id=_job_id)

    async def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    async def expire(self, key, ttl):
        return True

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


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(companies, "get_arq_pool", lambda: fake)
    monkeypatch.setattr(settings, "research_backend", "sourcing")
    monkeypatch.setattr(settings, "research_orchestration", "job")
    return fake


async def _save(db_session, user_id, *domains):
    for domain in domains:
        db_session.add(Company(user_id=user_id, domain=domain))
    await db_session.flush()


async def test_each_saved_domain_gets_its_own_job(db_session, redis):
    user = await make_user(db_session, "batch@research.test")
    await _save(db_session, user, "a.com", "b.com", "c.com")

    out = await companies.research_batch(
        ResearchBatchIn(domains=["a.com", "https://B.com/jobs", "c.com"]),
        user_id=user,
        goal_id=await goal_id_for(db_session, user),
        db=db_session,
    )

    assert out.started == 3 and out.skipped == []
    assert sorted(args[2] for _, args in redis.jobs) == ["a.com", "b.com", "c.com"]
    assert len(redis.jobs) == 3


async def test_unsaved_and_repeated_domains_do_not_start_research(db_session, redis):
    user = await make_user(db_session, "skip@research.test")
    other = await make_user(db_session, "other@research.test")
    await _save(db_session, user, "mine.com")
    await _save(db_session, other, "theirs.com")

    out = await companies.research_batch(
        ResearchBatchIn(domains=["mine.com", "mine.com", "theirs.com", "random.io"]),
        user_id=user,
        goal_id=await goal_id_for(db_session, user),
        db=db_session,
    )

    assert out.started == 1
    assert out.skipped == ["theirs.com", "random.io"]
    assert [args[2] for _, args in redis.jobs] == ["mine.com"]


async def test_the_batch_needs_the_sourcing_job_backend(db_session, redis, monkeypatch):
    monkeypatch.setattr(settings, "research_backend", "legacy")
    user = await make_user(db_session, "legacy@research.test")
    await _save(db_session, user, "a.com")

    with pytest.raises(HTTPException) as failure:
        await companies.research_batch(
            ResearchBatchIn(domains=["a.com"]), user_id=user, db=db_session
        )

    assert failure.value.status_code == 409
    assert redis.jobs == []


async def test_a_batch_holds_between_one_and_twenty_domains():
    ResearchBatchIn(domains=[f"c{i}.com" for i in range(20)])
    with pytest.raises(ValidationError):
        ResearchBatchIn(domains=[])
    with pytest.raises(ValidationError):
        ResearchBatchIn(domains=[f"c{i}.com" for i in range(21)])


async def test_the_company_list_carries_the_fit_fields(db_session):
    user = await make_user(db_session, "fit@research.test")
    company = Company(
        user_id=user,
        domain="fit.com",
        fit_score=82,
        fit_reasons=["Matches your target Backend Engineer"],
        verified_via="ats_proof",
        match_source="index",
    )
    db_session.add(company)
    await db_session.flush()

    out = CompanyOut.model_validate(company)

    assert (out.fit_score, out.verified_via, out.match_source) == (82, "ats_proof", "index")
    assert out.fit_reasons == ["Matches your target Backend Engineer"]
