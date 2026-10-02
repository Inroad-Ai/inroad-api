"""Orchestrator tests: the claims in the README, made falsifiable.

These are the tests that actually prove the point of the project:

1. the three lookups run concurrently, so wall time is max(), not sum()
2. one tool failing leaves the other two intact
3. one tool hanging is cut off at its own budget, not the caller's patience
4. nothing a tool does can raise past run_research()

Point 2 and 3 are the ones that break the moment someone "simplifies" the
error handling in _run_tool: asyncio.TaskGroup cancels every sibling as soon
as one child raises, so removing that except clause silently turns a partial
dossier into no dossier at all.
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.core.config import settings
from app.core.llm.base import BaseLLMProvider, SchemaT
from app.schemas.dossier import (
    CompanyDossier,
    CompanyProfile,
    HiringResult,
    HomepageResult,
    LinkedInCompanyResult,
    NewsResult,
    PeopleResult,
    Person,
    PersonRole,
)
from app.services import research

pytestmark = pytest.mark.asyncio

SLEEP = 0.30  # each fake tool's latency; comfortably above scheduler noise


def homepage_stub() -> HomepageResult:
    return HomepageResult(
        url="https://acme.com/",
        final_url="https://acme.com/",
        status_code=200,
        title="Acme",
        word_count=10,
    )


def news_stub() -> NewsResult:
    return NewsResult(query="Acme", count=0, items=[])


def hiring_stub() -> HiringResult:
    return HiringResult(is_hiring=True, open_roles=3, source="greenhouse")


def patch_tools(monkeypatch, *, homepage=None, news=None, hiring=None) -> None:
    """Swap the three tools for fakes. run_research imports them by name, so
    patching the attributes on the research module is what the code sees."""

    async def default_homepage(domain, client=None):
        await asyncio.sleep(SLEEP)
        return homepage_stub()

    async def default_news(domain, client=None):
        await asyncio.sleep(SLEEP)
        return news_stub()

    async def default_hiring(domain, client=None):
        await asyncio.sleep(SLEEP)
        return hiring_stub()

    monkeypatch.setattr(research, "fetch_homepage", homepage or default_homepage)
    monkeypatch.setattr(research, "fetch_news", news or default_news)
    monkeypatch.setattr(research, "check_hiring", hiring or default_hiring)


# --------------------------------------------------------------------------
# 1. concurrency
# --------------------------------------------------------------------------


async def test_all_three_tools_run_concurrently(monkeypatch):
    patch_tools(monkeypatch)

    started = time.perf_counter()
    dossier = await research.run_research("acme.com")
    elapsed = time.perf_counter() - started

    assert isinstance(dossier, CompanyDossier)
    assert dossier.partial is False
    assert dossier.errors == {}
    assert dossier.homepage and dossier.news and dossier.hiring

    # The whole assertion of the project: 3 x SLEEP of work in ~1 x SLEEP of
    # wall time. Sequential execution would land near 0.90s here.
    assert elapsed < SLEEP * 2, f"took {elapsed:.2f}s, tools ran sequentially"
    assert elapsed >= SLEEP * 0.9


async def test_elapsed_ms_is_reported_and_sane(monkeypatch):
    patch_tools(monkeypatch)
    dossier = await research.run_research("acme.com")
    assert SLEEP * 900 <= dossier.elapsed_ms < SLEEP * 2000


# --------------------------------------------------------------------------
# 2. partial failure
# --------------------------------------------------------------------------


async def test_one_failing_tool_does_not_take_down_the_others(monkeypatch):
    async def broken_news(domain, client=None):
        await asyncio.sleep(0.01)
        raise httpx.ConnectError("dns exploded", request=httpx.Request("GET", "https://x"))

    patch_tools(monkeypatch, news=broken_news)

    dossier = await research.run_research("acme.com")

    assert dossier.news is None
    assert "news" in dossier.errors
    assert dossier.errors["news"] == "could not connect"
    assert dossier.partial is True

    # The other two are unharmed - no sibling cancellation.
    assert dossier.homepage is not None
    assert dossier.homepage.title == "Acme"
    assert dossier.hiring is not None
    assert dossier.hiring.open_roles == 3


async def test_progress_reports_real_source_outcomes_and_brief_phase(monkeypatch):
    async def broken_news(domain, client=None):
        raise httpx.ConnectError("offline", request=httpx.Request("GET", "https://x"))

    patch_tools(monkeypatch, news=broken_news)
    events: list[dict[str, str]] = []

    await research.run_research("acme.com", on_progress=events.append)

    assert events[0] == {"type": "phase", "phase": "gathering"}
    assert {event["source"]: event["status"] for event in events if event["type"] == "source"} == {
        "homepage": "done",
        "news": "failed",
        "hiring": "done",
    }
    assert events[-1] == {"type": "phase", "phase": "creating_brief"}


async def test_progress_callback_failure_does_not_cancel_research(monkeypatch):
    patch_tools(monkeypatch)

    def broken_callback(_event):
        raise RuntimeError("progress consumer disconnected")

    dossier = await research.run_research("acme.com", on_progress=broken_callback)

    assert dossier.partial is False
    assert dossier.homepage is not None
    assert dossier.news is not None
    assert dossier.hiring is not None


async def test_all_three_failing_still_returns_a_dossier(monkeypatch):
    async def boom(domain, client=None):
        raise RuntimeError("nope")

    patch_tools(monkeypatch, homepage=boom, news=boom, hiring=boom)

    dossier = await research.run_research("acme.com")

    assert (dossier.homepage, dossier.news, dossier.hiring) == (None, None, None)
    assert set(dossier.errors) == {"homepage", "news", "hiring"}
    assert all(v.startswith("RuntimeError") for v in dossier.errors.values())
    assert dossier.partial is True


async def test_http_status_error_is_described_not_leaked(monkeypatch):
    async def not_found(domain, client=None):
        request = httpx.Request("GET", "https://acme.com/")
        raise httpx.HTTPStatusError(
            "404", request=request, response=httpx.Response(404, request=request)
        )

    patch_tools(monkeypatch, homepage=not_found)

    dossier = await research.run_research("acme.com")

    assert dossier.errors["homepage"] == "upstream returned 404"
    assert "Traceback" not in dossier.errors["homepage"]


# --------------------------------------------------------------------------
# 3. per-tool timeout
# --------------------------------------------------------------------------


async def test_hanging_tool_is_cut_off_at_its_own_budget(monkeypatch):
    monkeypatch.setattr(settings, "service_timeout", 0.2)

    async def hangs_forever(domain, client=None):
        await asyncio.sleep(30)
        raise AssertionError("should never get here")

    async def quick_homepage(domain, client=None):
        await asyncio.sleep(0.01)
        return homepage_stub()

    async def quick_hiring(domain, client=None):
        await asyncio.sleep(0.01)
        return hiring_stub()

    patch_tools(monkeypatch, homepage=quick_homepage, news=hangs_forever, hiring=quick_hiring)

    started = time.perf_counter()
    dossier = await research.run_research("acme.com")
    elapsed = time.perf_counter() - started

    # We waited for the timeout, not for the hang.
    assert elapsed < 1.0, f"took {elapsed:.2f}s - the hang was not bounded"
    assert dossier.news is None
    assert dossier.errors["news"] == "timed out after 0.2s"
    assert dossier.homepage is not None
    assert dossier.hiring is not None
    assert dossier.partial is True


async def test_overall_timeout_backstops_a_tool_that_ignores_its_budget(monkeypatch):
    """asyncio.timeout only fires at an await point. A tool that blocks without
    yielding escapes its own budget, so the orchestrator keeps a second one."""
    monkeypatch.setattr(settings, "service_timeout", 5.0)
    monkeypatch.setattr(settings, "total_timeout", 0.25)

    async def slow_but_within_service_budget(domain, client=None):
        await asyncio.sleep(2.0)
        return news_stub()

    async def quick(domain, client=None):
        return homepage_stub()

    patch_tools(
        monkeypatch,
        homepage=quick,
        news=slow_but_within_service_budget,
        hiring=slow_but_within_service_budget,
    )

    started = time.perf_counter()
    dossier = await research.run_research("acme.com")
    elapsed = time.perf_counter() - started

    assert elapsed < 1.0
    assert dossier.homepage is not None
    assert dossier.news is None
    assert dossier.errors["news"] == "cancelled by overall request timeout"


# --------------------------------------------------------------------------
# 4. nothing escapes
# --------------------------------------------------------------------------


async def test_base_exception_subclass_from_a_tool_does_not_escape(monkeypatch):
    async def weird(domain, client=None):
        raise ValueError("malformed upstream payload")

    patch_tools(monkeypatch, hiring=weird)

    dossier = await research.run_research("acme.com")  # must not raise

    assert dossier.hiring is None
    assert "ValueError" in dossier.errors["hiring"]


async def test_dossier_is_json_serialisable_when_partial(monkeypatch):
    async def boom(domain, client=None):
        raise RuntimeError("nope")

    patch_tools(monkeypatch, news=boom)

    payload = (await research.run_research("acme.com")).model_dump(mode="json")

    assert payload["news"] is None
    assert payload["partial"] is True
    assert payload["domain"] == "acme.com"
    assert isinstance(payload["elapsed_ms"], int)


# --------------------------------------------------------------------------
# 5. Stage 2: LinkedIn follow-up and profile synthesis
# --------------------------------------------------------------------------


class FakeProvider(BaseLLMProvider):
    def __init__(self, result):
        self._result = result

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


PROFILE = CompanyProfile(what_it_does="Builds rockets.")
PERSON = Person(name="Jane Doe", role_category=PersonRole.founder, source="team-page")


def homepage_with_linkedin() -> HomepageResult:
    result = homepage_stub()
    return result.model_copy(update={"linkedin_url": "https://linkedin.com/company/acme"})


async def test_linkedin_is_fetched_when_homepage_finds_a_url(monkeypatch):
    async def homepage_with_linkedin_url(domain, client=None):
        return homepage_with_linkedin()

    patch_tools(monkeypatch, homepage=homepage_with_linkedin_url)

    async def fake_fetch_linkedin(url):
        assert url == "https://linkedin.com/company/acme"
        return LinkedInCompanyResult(url=url, raw_text="Acme Inc, 200 employees")

    monkeypatch.setattr(research, "fetch_linkedin_company", fake_fetch_linkedin)

    dossier = await research.run_research("acme.com")

    assert dossier.linkedin is not None
    assert dossier.linkedin.raw_text == "Acme Inc, 200 employees"


async def test_linkedin_is_skipped_without_a_url(monkeypatch):
    patch_tools(monkeypatch)  # default homepage_stub has no linkedin_url

    called = False

    async def fake_fetch_linkedin(url):
        nonlocal called
        called = True
        return LinkedInCompanyResult(url=url, raw_text="should not be called")

    monkeypatch.setattr(research, "fetch_linkedin_company", fake_fetch_linkedin)

    dossier = await research.run_research("acme.com")

    assert called is False
    assert dossier.linkedin is None
    assert "linkedin" not in dossier.errors


async def test_people_step_skipped_without_a_provider(monkeypatch):
    patch_tools(monkeypatch)

    async def unreachable(*args, **kwargs):
        raise AssertionError("find_company_people should not run without a provider")

    monkeypatch.setattr(research, "find_company_people", unreachable)

    dossier = await research.run_research("acme.com")

    assert dossier.people is None
    assert "people" not in dossier.errors


async def test_people_step_runs_and_uses_hiring_company_name_as_hint(monkeypatch):
    async def hiring_with_name(domain, client=None):
        return hiring_stub().model_copy(update={"company_name": "Acme Rockets"})

    patch_tools(monkeypatch, hiring=hiring_with_name)

    async def fake_find_people(domain, company_name_hint, provider, client, homepage=None):
        assert domain == "acme.com"
        assert company_name_hint == "Acme Rockets"
        return PeopleResult(people=[PERSON])

    monkeypatch.setattr(research, "find_company_people", fake_find_people)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert dossier.people == PeopleResult(people=[PERSON])


async def test_people_step_failure_is_recorded_without_failing_the_dossier(monkeypatch):
    patch_tools(monkeypatch)

    async def broken_find_people(domain, company_name_hint, provider, client, homepage=None):
        raise RuntimeError("olostep exploded")

    monkeypatch.setattr(research, "find_company_people", broken_find_people)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert dossier.people is None
    assert "people" in dossier.errors
    assert dossier.partial is True


async def test_contact_enrichment_is_skipped_without_any_connected_credentials(monkeypatch):
    patch_tools(monkeypatch)

    async def fake_find_people(domain, company_name_hint, provider, client, homepage=None):
        return PeopleResult(people=[PERSON])

    monkeypatch.setattr(research, "find_company_people", fake_find_people)

    async def unreachable(*args, **kwargs):
        raise AssertionError("enrich_missing_contacts should not run with no connected connector")

    monkeypatch.setattr(research, "enrich_missing_contacts", unreachable)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert dossier.people == PeopleResult(people=[PERSON])
    assert "contact-enrichment" not in dossier.errors


async def test_contact_enrichment_runs_and_replaces_people_when_credentials_are_supplied(
    monkeypatch,
):
    patch_tools(monkeypatch)

    async def fake_find_people(domain, company_name_hint, provider, client, homepage=None):
        return PeopleResult(people=[PERSON])

    monkeypatch.setattr(research, "find_company_people", fake_find_people)

    enriched_person = PERSON.model_copy(
        update={"email": "jane@acme.com", "source": "team-page+hunter"}
    )

    async def fake_enrich(people_result, domain, company_name_hint, credentials):
        assert domain == "acme.com"
        assert credentials == {"hunter": "the-key"}
        return PeopleResult(people=[enriched_person])

    monkeypatch.setattr(research, "enrich_missing_contacts", fake_enrich)

    dossier = await research.run_research(
        "acme.com", provider=FakeProvider(PROFILE), enrichment_credentials={"hunter": "the-key"}
    )

    assert dossier.people == PeopleResult(people=[enriched_person])
    assert "contact-enrichment" not in dossier.errors


async def test_contact_enrichment_failure_is_recorded_without_failing_the_dossier(monkeypatch):
    patch_tools(monkeypatch)

    async def fake_find_people(domain, company_name_hint, provider, client, homepage=None):
        return PeopleResult(people=[PERSON])

    monkeypatch.setattr(research, "find_company_people", fake_find_people)

    async def broken_enrich(people_result, domain, company_name_hint, credentials):
        raise RuntimeError("enrichment exploded")

    monkeypatch.setattr(research, "enrich_missing_contacts", broken_enrich)

    dossier = await research.run_research(
        "acme.com", provider=FakeProvider(PROFILE), enrichment_credentials={"apollo": "the-token"}
    )

    # The people found before the failed enrichment step are kept, not lost.
    assert dossier.people == PeopleResult(people=[PERSON])
    assert "contact-enrichment" in dossier.errors
    assert dossier.partial is True


async def test_synthesis_is_skipped_without_a_provider(monkeypatch):
    patch_tools(monkeypatch)

    async def unreachable(**kwargs):
        raise AssertionError("synthesize_profile should not run without a provider")

    monkeypatch.setattr(research, "synthesize_profile", unreachable)

    dossier = await research.run_research("acme.com")

    assert dossier.profile is None
    assert "profile" not in dossier.errors


async def test_synthesis_populates_profile_when_provider_given(monkeypatch):
    patch_tools(monkeypatch)

    async def fake_synthesize(**kwargs):
        assert kwargs["hiring"] is not None
        return PROFILE

    monkeypatch.setattr(research, "synthesize_profile", fake_synthesize)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert dossier.profile == PROFILE
    assert dossier.partial is False


def arabic_homepage_stub() -> HomepageResult:
    result = homepage_stub()
    return result.model_copy(update={"title": "حساب بنكي متكامل"})


async def test_homepage_translation_runs_when_content_is_non_english(monkeypatch):
    async def homepage_in_arabic(domain, client=None):
        return arabic_homepage_stub()

    patch_tools(monkeypatch, homepage=homepage_in_arabic)

    async def fake_translate(result, provider):
        assert result.title == "حساب بنكي متكامل"
        return result.model_copy(update={"title": "Integrated bank account"})

    monkeypatch.setattr(research, "translate_homepage_to_english", fake_translate)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert dossier.homepage.title == "Integrated bank account"


async def test_homepage_translation_skipped_for_english_content(monkeypatch):
    patch_tools(monkeypatch)  # default homepage_stub's title is "Acme"

    called = False

    async def fake_translate(result, provider):
        nonlocal called
        called = True
        return result

    monkeypatch.setattr(research, "translate_homepage_to_english", fake_translate)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert called is False
    assert dossier.homepage.title == "Acme"


async def test_homepage_translation_skipped_without_a_provider(monkeypatch):
    async def homepage_in_arabic(domain, client=None):
        return arabic_homepage_stub()

    patch_tools(monkeypatch, homepage=homepage_in_arabic)

    called = False

    async def fake_translate(result, provider):
        nonlocal called
        called = True
        return result

    monkeypatch.setattr(research, "translate_homepage_to_english", fake_translate)

    dossier = await research.run_research("acme.com")

    assert called is False
    assert dossier.homepage.title == "حساب بنكي متكامل"


async def test_homepage_translation_failure_is_recorded_not_raised(monkeypatch):
    async def homepage_in_arabic(domain, client=None):
        return arabic_homepage_stub()

    patch_tools(monkeypatch, homepage=homepage_in_arabic)

    async def broken_translate(result, provider):
        raise RuntimeError("translation exploded")

    monkeypatch.setattr(research, "translate_homepage_to_english", broken_translate)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert dossier.homepage is not None
    assert dossier.homepage.title == "حساب بنكي متكامل"
    assert "homepage-translation" in dossier.errors
    assert dossier.partial is True


def careers_page_hiring_stub() -> HiringResult:
    return HiringResult(
        is_hiring=True,
        open_roles=None,
        source="careers-page",
        careers_url="https://acme.com/careers",
    )


async def test_careers_page_roles_are_extracted_when_source_is_careers_page(monkeypatch):
    async def hiring_with_careers_page(domain, client=None):
        return careers_page_hiring_stub()

    patch_tools(monkeypatch, hiring=hiring_with_careers_page)

    async def fake_enrich(result, provider):
        assert result.careers_url == "https://acme.com/careers"
        return result.model_copy(update={"sample_roles": ["Staff Engineer"], "open_roles": 1})

    monkeypatch.setattr(research, "enrich_careers_page_roles", fake_enrich)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert dossier.hiring.sample_roles == ["Staff Engineer"]
    assert dossier.hiring.open_roles == 1


async def test_careers_page_roles_skipped_without_a_provider(monkeypatch):
    async def hiring_with_careers_page(domain, client=None):
        return careers_page_hiring_stub()

    patch_tools(monkeypatch, hiring=hiring_with_careers_page)

    called = False

    async def fake_enrich(result, provider):
        nonlocal called
        called = True
        return result

    monkeypatch.setattr(research, "enrich_careers_page_roles", fake_enrich)

    dossier = await research.run_research("acme.com")

    assert called is False
    assert dossier.hiring.source == "careers-page"


async def test_careers_page_roles_skipped_when_source_is_not_careers_page(monkeypatch):
    patch_tools(monkeypatch)  # default hiring_stub has source="greenhouse"

    called = False

    async def fake_enrich(result, provider):
        nonlocal called
        called = True
        return result

    monkeypatch.setattr(research, "enrich_careers_page_roles", fake_enrich)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert called is False
    assert dossier.hiring.source == "greenhouse"


async def test_careers_page_roles_extraction_failure_is_recorded_not_raised(monkeypatch):
    async def hiring_with_careers_page(domain, client=None):
        return careers_page_hiring_stub()

    patch_tools(monkeypatch, hiring=hiring_with_careers_page)

    async def broken_enrich(result, provider):
        raise RuntimeError("scrape exploded")

    monkeypatch.setattr(research, "enrich_careers_page_roles", broken_enrich)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert dossier.hiring is not None
    assert dossier.hiring.source == "careers-page"
    assert dossier.hiring.sample_roles == []
    assert "careers-roles" in dossier.errors
    assert dossier.partial is True


async def test_synthesis_failure_is_recorded_not_raised(monkeypatch):
    patch_tools(monkeypatch)

    async def broken_synthesize(**kwargs):
        raise RuntimeError("model exploded")

    monkeypatch.setattr(research, "synthesize_profile", broken_synthesize)

    dossier = await research.run_research("acme.com", provider=FakeProvider(PROFILE))

    assert dossier.profile is None
    assert "profile" in dossier.errors
    assert dossier.partial is True
    # The mechanical fields are untouched by a synthesis failure.
    assert dossier.homepage is not None
    assert dossier.hiring is not None
