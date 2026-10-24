"""The shared research cache holds public company data for every user; a
user's Apollo/Hunter results are theirs alone. These pin both halves: what
one user's enrichment found never reaches another user, and the public part
of the dossier is still reused across users instead of recrawled."""

from __future__ import annotations

import asyncio
import logging
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.llm.base import BaseLLMProvider, SchemaT
from app.core.logging import configure_logging
from app.db.cache import cache, restricted_cache
from app.schemas.dossier import (
    CompanyDossier,
    CompanyProfile,
    HiringResult,
    HomepageResult,
    NewsResult,
    PeopleResult,
    Person,
    PersonRole,
)
from app.services import research

pytestmark = pytest.mark.asyncio

USER_A = uuid4()
USER_B = uuid4()
A_CREDENTIALS = {"apollo": "user-a-secret-token"}
B_CREDENTIALS = {"hunter": "user-b-secret-key"}

PUBLISHED = Person(
    name="Pat Founder",
    role_category=PersonRole.founder,
    title="CEO",
    email="pat@acme.com",
    source="team-page",
)
UNPUBLISHED = Person(name="Jane Recruiter", role_category=PersonRole.recruiter, source="team-page")


class FakeProvider(BaseLLMProvider):
    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        return CompanyProfile(what_it_does="Builds rockets.")  # type: ignore[return-value]


def homepage_stub() -> HomepageResult:
    return HomepageResult(
        url="https://acme.com/", final_url="https://acme.com/", status_code=200, title="Acme"
    )


@pytest.fixture
def calls(monkeypatch) -> dict[str, list]:
    """Counts every tool call and records which credentials each enrichment
    call was made with, so a test can tell whose provider account ran."""
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    seen: dict[str, list] = {"homepage": [], "news": [], "hiring": [], "people": [], "enrich": []}

    async def homepage(domain, client=None):
        seen["homepage"].append(domain)
        return homepage_stub()

    async def news(domain, client=None):
        seen["news"].append(domain)
        return NewsResult(query=domain)

    async def hiring(domain, client=None):
        seen["hiring"].append(domain)
        return HiringResult(is_hiring=True, open_roles=3, source="greenhouse", company_name="Acme")

    async def people(domain, company_name_hint, provider, client, homepage=None):
        seen["people"].append(domain)
        return PeopleResult(people=[PUBLISHED, UNPUBLISHED])

    async def enrich(people_result, domain, company_name_hint, credentials):
        seen["enrich"].append(dict(credentials))
        provider = next(iter(credentials))
        filled = [
            person
            if person.email
            else person.model_copy(
                update={
                    "email": f"{provider}-found@acme.com",
                    "source": f"{person.source}+{provider}",
                }
            )
            for person in people_result.people
        ]
        return PeopleResult(people=filled)

    monkeypatch.setattr(research, "fetch_homepage", homepage)
    monkeypatch.setattr(research, "fetch_news", news)
    monkeypatch.setattr(research, "check_hiring", hiring)
    monkeypatch.setattr(research, "find_company_people", people)
    monkeypatch.setattr(research, "enrich_missing_contacts", enrich)
    return seen


def emails(dossier: CompanyDossier) -> set[str]:
    assert dossier.people is not None
    return {person.email for person in dossier.people.people if person.email}


async def run(user_id, credentials=None, **kwargs) -> CompanyDossier:
    return await research.run_research(
        "acme.com",
        user_id=user_id,
        provider=FakeProvider(),
        enrichment_credentials=credentials,
        **kwargs,
    )


async def test_user_a_enrichment_never_reaches_user_b(calls):
    a = await run(USER_A, A_CREDENTIALS)
    b = await run(USER_B)

    assert "apollo-found@acme.com" in emails(a)
    assert emails(b) == {"pat@acme.com"}
    assert all("+apollo" not in person.source for person in b.people.people)


async def test_public_company_data_is_reused_across_users(calls):
    a = await run(USER_A, A_CREDENTIALS)
    b = await run(USER_B)

    assert len(calls["homepage"]) == len(calls["people"]) == 1
    assert b.from_cache is True
    assert b.homepage == a.homepage
    assert b.hiring == a.hiring
    assert b.profile == a.profile
    # A name and email the company published itself is public company data.
    assert PUBLISHED in b.people.people


async def test_the_shared_cache_entry_never_holds_enrichment(calls):
    await run(USER_A, A_CREDENTIALS)

    shared = cache.get("acme.com")
    assert emails(shared) == {"pat@acme.com"}
    assert "contact-enrichment" not in shared.errors


async def test_user_b_on_a_cache_hit_is_enriched_with_their_own_account_only(calls):
    await run(USER_A, A_CREDENTIALS)
    b = await run(USER_B, B_CREDENTIALS)

    assert calls["enrich"] == [A_CREDENTIALS, B_CREDENTIALS]
    assert emails(b) == {"pat@acme.com", "hunter-found@acme.com"}
    assert len(calls["homepage"]) == 1
    # A provider was called for this request, so it was not served purely from cache.
    assert b.from_cache is False


async def test_a_users_own_repeat_hit_reuses_their_overlay_without_a_provider_call(calls):
    await run(USER_A, A_CREDENTIALS)
    again = await run(USER_A, A_CREDENTIALS)

    assert len(calls["enrich"]) == 1
    assert again.from_cache is True
    assert "apollo-found@acme.com" in emails(again)


async def test_disconnecting_a_provider_drops_its_overlay(calls):
    await run(USER_A, A_CREDENTIALS)
    after = await run(USER_A)

    assert emails(after) == {"pat@acme.com"}


async def test_a_refreshed_shared_entry_invalidates_the_old_overlay(calls, monkeypatch):
    monkeypatch.setattr(settings, "cache_ttl_seconds", 0.05)
    await run(USER_A, A_CREDENTIALS)
    await asyncio.sleep(0.08)
    refreshed = await run(USER_A, A_CREDENTIALS)

    assert len(calls["homepage"]) == 2
    assert len(calls["enrich"]) == 2
    assert "apollo-found@acme.com" in emails(refreshed)


async def test_an_overlay_is_not_reused_once_the_shared_entry_is_replaced(calls):
    await run(USER_A, A_CREDENTIALS)
    cache.set("acme.com", cache.get("acme.com").model_copy())

    await run(USER_A, A_CREDENTIALS)

    assert len(calls["enrich"]) == 2


async def test_partial_cache_hit_refreshes_only_the_failed_source_and_stays_clean(calls):
    cache.set(
        "acme.com",
        CompanyDossier(
            domain="acme.com",
            homepage=homepage_stub(),
            news=NewsResult(query="acme.com"),
            errors={"hiring": "could not connect"},
            partial=True,
        ),
    )

    a = await run(USER_A, A_CREDENTIALS)

    assert calls["homepage"] == [] and calls["news"] == []
    assert len(calls["hiring"]) == 1
    assert "apollo-found@acme.com" in emails(a)
    shared = cache.get("acme.com")
    assert shared.partial is False
    assert emails(shared) == {"pat@acme.com"}


async def test_a_failed_enrichment_is_the_callers_error_not_the_shared_entrys(calls, monkeypatch):
    async def broken(people_result, domain, company_name_hint, credentials):
        raise RuntimeError("provider down")

    monkeypatch.setattr(research, "enrich_missing_contacts", broken)

    a = await run(USER_A, A_CREDENTIALS)
    b = await run(USER_B)

    assert a.partial is True and "contact-enrichment" in a.errors
    assert b.partial is False and "contact-enrichment" not in b.errors
    assert cache.get("acme.com").partial is False


async def test_concurrent_users_each_get_only_their_own_enrichment(calls):
    a, b, c = await asyncio.gather(
        run(USER_A, A_CREDENTIALS), run(USER_B), run(USER_B, B_CREDENTIALS)
    )

    assert "apollo-found@acme.com" in emails(a)
    assert emails(b) == {"pat@acme.com"}
    assert emails(c) == {"pat@acme.com", "hunter-found@acme.com"}
    assert emails(cache.get("acme.com")) == {"pat@acme.com"}


async def test_a_slower_partial_run_does_not_replace_a_complete_entry(calls, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_failing_news(domain, client=None):
        entered.set()
        await release.wait()
        raise RuntimeError("feed down")

    monkeypatch.setattr(research, "fetch_news", slow_failing_news)
    slow = asyncio.create_task(run(USER_B))
    await entered.wait()

    async def news(domain, client=None):
        return NewsResult(query=domain)

    monkeypatch.setattr(research, "fetch_news", news)
    complete = await run(USER_A)
    release.set()
    partial = await slow

    assert complete.partial is False
    assert partial.partial is True
    assert cache.get("acme.com").partial is False


async def test_without_a_user_there_is_no_overlay_to_reuse(calls):
    await research.run_research(
        "acme.com", provider=FakeProvider(), enrichment_credentials=A_CREDENTIALS
    )
    await research.run_research(
        "acme.com", provider=FakeProvider(), enrichment_credentials=A_CREDENTIALS
    )

    assert len(calls["enrich"]) == 2
    assert len(restricted_cache) == 0


async def test_cache_keys_carry_no_credentials(calls):
    await run(USER_A, A_CREDENTIALS)
    await run(USER_B, B_CREDENTIALS)

    keys = list(cache._entries) + list(restricted_cache._entries)
    assert keys
    for key in keys:
        assert "user-a-secret-token" not in key
        assert "user-b-secret-key" not in key


async def test_research_logs_carry_no_credentials(calls, monkeypatch, caplog):
    async def broken(people_result, domain, company_name_hint, credentials):
        raise RuntimeError("provider down")

    caplog.set_level(logging.DEBUG)
    await run(USER_A, A_CREDENTIALS)
    monkeypatch.setattr(research, "enrich_missing_contacts", broken)
    await run(USER_B, B_CREDENTIALS)

    assert "user-a-secret-token" not in caplog.text
    assert "user-b-secret-key" not in caplog.text


async def test_request_urls_are_not_logged_at_info():
    """Hunter's key travels in the query string, and httpx logs full request
    URLs at INFO."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    try:
        configure_logging()
        assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
        assert not logging.getLogger("httpcore").isEnabledFor(logging.INFO)
    finally:
        root.handlers = saved_handlers
        root.setLevel(saved_level)
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.NOTSET)
