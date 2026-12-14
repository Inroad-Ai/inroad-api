"""The monthly cap on provider lookups, and the persisted miss cache. Real
test database for the counter; providers mocked at the lookup boundary."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from redis.exceptions import RedisError

from app.core.errors import AppError
from app.core.settings import settings as pg_settings
from app.db import enrichment_usage as usage_db
from app.db import profiles as profiles_db
from app.schemas.dossier import (
    CompanyDossier,
    CompanyProfile,
    HiringResult,
    PeopleResult,
    Person,
    PersonRole,
    RolePosting,
)
from app.services import companies as companies_service
from app.services import contacts as contacts_service
from app.services.connectors import enrichment, enrichment_budget, hunter, miss_cache
from app.services.connectors.contact_match import ContactMatch, FoundContact
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio

HIT = ContactMatch(email="jane@acme.com", linkedin_url=None)
EMPTY = ContactMatch(email=None, linkedin_url=None)
MONTH = datetime.now(UTC).date().replace(day=1)


@pytest.fixture
def cap(monkeypatch):
    def set_cap(value: int) -> None:
        monkeypatch.setattr(pg_settings, "enrichment_monthly_cap", value)

    return set_cap


async def _used(db_session, owner) -> int:
    return await usage_db.lookups_used(db_session, user_id=owner, month=MONTH)


async def test_the_default_cap_is_one_hundred_lookups_a_month():
    assert pg_settings.enrichment_monthly_cap == 100


async def test_lookups_are_counted_up_to_the_cap_then_refused(db_session, cap):
    owner = await make_user(db_session, "cap@budget.test")
    cap(3)

    for _ in range(3):
        await enrichment_budget.spend_lookup(db_session, user_id=owner)

    with pytest.raises(AppError) as exc_info:
        await enrichment_budget.spend_lookup(db_session, user_id=owner)
    error = exc_info.value
    assert (error.code, error.status_code) == ("enrichment_cap_reached", 429)
    assert error.details == {"cap": 3, "used": 3}
    assert await _used(db_session, owner) == 3


async def test_a_cap_of_zero_refuses_every_lookup(db_session, cap):
    owner = await make_user(db_session, "zero@budget.test")
    cap(0)

    with pytest.raises(AppError) as exc_info:
        await enrichment_budget.spend_lookup(db_session, user_id=owner)

    assert exc_info.value.code == "enrichment_cap_reached"
    assert await _used(db_session, owner) == 0


async def test_each_user_has_their_own_count(db_session, cap):
    first = await make_user(db_session, "one@budget.test")
    second = await make_user(db_session, "two@budget.test")
    cap(1)

    await enrichment_budget.spend_lookup(db_session, user_id=first)
    await enrichment_budget.spend_lookup(db_session, user_id=second)

    assert (await _used(db_session, first), await _used(db_session, second)) == (1, 1)


async def test_a_new_month_starts_from_zero(db_session, cap):
    owner = await make_user(db_session, "month@budget.test")
    cap(1)
    await enrichment_budget.spend_lookup(db_session, user_id=owner)

    next_month = datetime(MONTH.year + (MONTH.month // 12), MONTH.month % 12 + 1, 1).date()
    assert await usage_db.try_spend_lookup(db_session, user_id=owner, month=next_month, cap=1)
    assert await _used(db_session, owner) == 1


def _providers(monkeypatch, *, results: dict[str, ContactMatch]):
    calls: list[str] = []

    async def credentials(_db, *, user_id):
        return {"apollo": "a-token", "hunter": "h-key"}

    async def lookup(provider, credential, name, organization_name, domain):
        calls.append(provider)
        return results[provider]

    monkeypatch.setattr(enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(enrichment, "_lookup", lookup)
    return calls


async def test_each_provider_call_counts_one_lookup(db_session, monkeypatch, cap):
    owner = await make_user(db_session, "perlookup@budget.test")
    cap(10)
    calls = _providers(monkeypatch, results={"apollo": EMPTY, "hunter": HIT})

    match, provider = await enrichment.find_contact_info(
        db_session, user_id=owner, name="Jane", organization_name="Acme", domain="acme.com"
    )

    assert (match, provider, calls) == (HIT, "hunter", ["apollo", "hunter"])
    assert await _used(db_session, owner) == 2


async def test_a_remembered_miss_costs_no_lookup(db_session, monkeypatch, cap):
    owner = await make_user(db_session, "cached@budget.test")
    cap(10)
    calls = _providers(monkeypatch, results={"apollo": EMPTY, "hunter": EMPTY})
    args = {"user_id": owner, "name": "Jane", "organization_name": "Acme", "domain": "acme.com"}

    first = await enrichment.find_contact_info(db_session, **args)
    again = await enrichment.find_contact_info(db_session, **args)

    assert (first, again) == ((None, None), (None, None))
    assert calls == ["apollo", "hunter"]
    assert await _used(db_session, owner) == 2


async def test_over_the_cap_no_provider_is_called(db_session, monkeypatch, cap):
    owner = await make_user(db_session, "over@budget.test")
    cap(1)
    calls = _providers(monkeypatch, results={"apollo": EMPTY, "hunter": HIT})

    with pytest.raises(AppError) as exc_info:
        await enrichment.find_contact_info(
            db_session, user_id=owner, name="Jane", organization_name="Acme", domain="acme.com"
        )

    assert exc_info.value.code == "enrichment_cap_reached"
    assert calls == ["apollo"]


# --- search for more people and the first pick ------------------------------


def _dossier() -> CompanyDossier:
    return CompanyDossier(
        domain="acme.com",
        hiring=HiringResult(
            is_hiring=True,
            role_postings=[RolePosting(title="Backend Engineer", url="https://boards.example/1")],
        ),
        people=PeopleResult(
            people=[
                Person(
                    name="Ada Founder",
                    role_category=PersonRole.founder,
                    title="Founder & CEO",
                    source="company-site",
                )
            ]
        ),
        profile=CompanyProfile(company_size="11-50 employees"),
    )


async def _researched_company(db_session, email: str):
    owner = await make_user(db_session, email)
    await profiles_db.upsert_profile(
        db_session,
        user_id=owner,
        values={
            "first_name": "Test",
            "last_name": "User",
            "email": email,
            "phone": "+920000000",
            "target_roles": ["Backend Engineer"],
            "work_preference": ["remote"],
            "location": "Lahore, Pakistan",
            "resume_parsed_json": {"skills": []},
        },
    )
    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )
    return owner, company


async def test_searching_for_more_people_counts_one_lookup_and_keeps_their_trust(
    db_session, monkeypatch, cap
):
    owner, company = await _researched_company(db_session, "search@budget.test")
    cap(5)

    async def credentials(_db, *, user_id):
        return {"hunter": "h-key"}

    async def domain_search(**_kwargs):
        return [
            FoundContact(
                name="Sam Hire",
                title="Technical Recruiter",
                email="sam@acme.com",
                linkedin_url=None,
                email_status="verified",
                email_confidence=92,
                provider="hunter",
            )
        ]

    monkeypatch.setattr(enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(hunter, "domain_search", domain_search)

    await contacts_service.find_more_contacts(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert await _used(db_session, owner) == 1
    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    sam = next(p for p in detail.people if p.name == "Sam Hire")
    assert (sam.email_status, sam.email_confidence, sam.email_provider) == (
        "verified",
        92,
        "hunter",
    )
    assert sam.email_checked_at is not None


async def test_searching_for_more_people_over_the_cap_never_calls_hunter(
    db_session, monkeypatch, cap
):
    owner, company = await _researched_company(db_session, "searchcap@budget.test")
    cap(0)

    async def credentials(_db, *, user_id):
        return {"hunter": "h-key"}

    async def domain_search(**_kwargs):
        raise AssertionError("over the cap")

    monkeypatch.setattr(enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(hunter, "domain_search", domain_search)

    with pytest.raises(AppError) as exc_info:
        await contacts_service.find_more_contacts(
            db_session,
            user_id=owner,
            company_id=company.id,
            goal_id=await goal_id_for(db_session, owner),
        )

    assert exc_info.value.code == "enrichment_cap_reached"


async def test_the_first_pick_lookup_over_the_cap_leaves_the_research_saved(
    db_session, monkeypatch, cap
):
    owner, company = await _researched_company(db_session, "firstcap@budget.test")
    cap(0)

    async def credentials(_db, *, user_id):
        return {"hunter": "h-key"}

    async def lookup(*_args):
        raise AssertionError("over the cap")

    monkeypatch.setattr(enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(enrichment, "_lookup", lookup)

    await contacts_service.enrich_first_pick(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert await _used(db_session, owner) == 0


# --- the miss cache ---------------------------------------------------------


class FakeRedis:
    def __init__(self) -> None:
        self.stored: dict[str, tuple[int, int]] = {}

    async def exists(self, key: str) -> int:
        return int(key in self.stored)

    async def set(self, key: str, value: int, ex: int) -> None:
        self.stored[key] = (value, ex)


async def test_a_miss_survives_a_restart_through_redis(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(miss_cache, "get_arq_pool", lambda: redis)
    monkeypatch.setattr(miss_cache.settings, "contact_enrichment_miss_ttl_seconds", 604800.0)

    await miss_cache.MissCache().add("acme.com:jane doe")

    assert await miss_cache.MissCache().has("acme.com:jane doe") is True
    assert await miss_cache.MissCache().has("acme.com:someone else") is False
    [(_value, ttl)] = redis.stored.values()
    assert ttl == 604800


async def test_redis_never_holds_the_name_or_domain(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(miss_cache, "get_arq_pool", lambda: redis)

    await miss_cache.MissCache().add("acme.com:jane doe")

    [key] = redis.stored
    assert "jane" not in key and "acme" not in key


async def test_without_redis_a_miss_is_kept_in_process(monkeypatch):
    def no_pool():
        raise RuntimeError("arq pool not started")

    monkeypatch.setattr(miss_cache, "get_arq_pool", no_pool)
    cache = miss_cache.MissCache()

    await cache.add("k")

    assert await cache.has("k") is True
    assert await cache.has("other") is False


async def test_a_redis_error_falls_back_to_the_process_cache(monkeypatch):
    class BrokenRedis:
        async def exists(self, key):
            raise RedisError("down")

        async def set(self, key, value, ex):
            raise RedisError("down")

    monkeypatch.setattr(miss_cache, "get_arq_pool", lambda: BrokenRedis())
    cache = miss_cache.MissCache()

    await cache.add("k")

    assert await cache.has("k") is True
    assert await cache.has("other") is False
