"""Unit tests for the people-finding tool: team-page extraction, when the
LinkedIn-search fallback fires and when it doesn't, the tier-1-wins merge
rule on a name collision, and dedup.
"""

from __future__ import annotations

import httpx
import pytest

from app.core.llm.base import BaseLLMProvider, SchemaT
from app.schemas.dossier import HomepageResult, PersonRole
from app.services import people
from app.services.olostep_client import SearchHit

pytestmark = pytest.mark.asyncio


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)


class FakeProvider(BaseLLMProvider):
    def __init__(self, results):
        # One result consumed per generate_structured call, in order - a
        # test exercising both tiers supplies two results.
        self._results = list(results) if isinstance(results, list) else [results]
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        self.prompts.append(prompt)
        result = self._results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


async def _async_return(value):
    return value


def _team_page_only_handler():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/about":
            return httpx.Response(200, text="team page")
        return httpx.Response(404)

    return handler


def _no_team_page_handler():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    return handler


# --------------------------------------------------------------------------
# team page discovery
# --------------------------------------------------------------------------


async def test_find_team_page_url_returns_first_hit():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/team":
            return httpx.Response(200, text="ok")
        return httpx.Response(404)

    async with client_for(handler) as client:
        url = await people.find_team_page_url("acme.com", client)

    assert url == "https://acme.com/team"


async def test_find_team_page_url_returns_none_when_nothing_answers():
    async with client_for(_no_team_page_handler()) as client:
        url = await people.find_team_page_url("acme.com", client)

    assert url is None


# --------------------------------------------------------------------------
# tier selection
# --------------------------------------------------------------------------


async def test_team_page_with_enough_people_skips_linkedin_fallback(monkeypatch):
    monkeypatch.setattr(
        people, "scrape", lambda url: _async_return("## Team\nJane, CEO\nJohn, CTO")
    )

    search_called = False

    async def fake_search(query, client=None):
        nonlocal search_called
        search_called = True
        return []

    monkeypatch.setattr(people, "search", fake_search)

    provider = FakeProvider(
        people._ExtractedPeople(
            people=[
                people._ExtractedPerson(
                    name="Jane Doe", role_category=PersonRole.founder, title="CEO"
                ),
                people._ExtractedPerson(
                    name="John Smith", role_category=PersonRole.executive, title="CTO"
                ),
            ]
        )
    )

    async with client_for(_team_page_only_handler()) as client:
        result = await people.find_company_people("acme.com", "Acme", provider, client)

    assert [p.name for p in result.people] == ["Jane Doe", "John Smith"]
    assert all(p.source == "team-page" for p in result.people)
    assert search_called is False


async def test_thin_team_page_triggers_linkedin_fallback(monkeypatch):
    monkeypatch.setattr(people, "scrape", lambda url: _async_return(f"profile at {url}"))

    async def fake_search(query, client=None):
        return [
            SearchHit(url="https://linkedin.com/in/jane-doe"),
            SearchHit(url="https://linkedin.com/company/acme"),
        ]

    monkeypatch.setattr(people, "search", fake_search)

    provider = FakeProvider(
        [
            people._ExtractedPeople(
                people=[
                    people._ExtractedPerson(
                        name="Jane Doe", role_category=PersonRole.founder, title="CEO"
                    )
                ]
            ),
            people._ExtractedPeople(
                people=[
                    people._ExtractedPerson(
                        name="Priya Shah",
                        role_category=PersonRole.recruiter,
                        title="Talent Acquisition",
                        linkedin_url="https://linkedin.com/in/priya-shah",
                    )
                ]
            ),
        ]
    )

    async with client_for(_team_page_only_handler()) as client:
        result = await people.find_company_people("acme.com", "Acme", provider, client)

    names = {p.name for p in result.people}
    assert names == {"Jane Doe", "Priya Shah"}
    sources = {p.name: p.source for p in result.people}
    assert sources["Jane Doe"] == "team-page"
    assert sources["Priya Shah"] == "linkedin-search"
    # the company-page url search returned is filtered out before it's ever scraped
    assert "https://linkedin.com/company/acme" not in provider.prompts[1]


async def test_no_team_page_still_tries_linkedin_fallback(monkeypatch):
    scraped_urls: list[str] = []

    def fake_scrape(url):
        scraped_urls.append(url)
        return _async_return(f"profile at {url}")

    monkeypatch.setattr(people, "scrape", fake_scrape)

    async def fake_search(query, client=None):
        return [SearchHit(url="https://linkedin.com/in/founder-x")]

    monkeypatch.setattr(people, "search", fake_search)

    provider = FakeProvider(
        people._ExtractedPeople(
            people=[
                people._ExtractedPerson(
                    name="Founder X",
                    role_category=PersonRole.founder,
                    linkedin_url="https://linkedin.com/in/founder-x",
                )
            ]
        )
    )

    async with client_for(_no_team_page_handler()) as client:
        result = await people.find_company_people("acme.com", None, provider, client)

    assert [p.name for p in result.people] == ["Founder X"]
    assert result.people[0].source == "linkedin-search"
    assert scraped_urls == ["https://linkedin.com/in/founder-x"]


async def test_no_people_found_is_an_empty_result_not_an_error(monkeypatch):
    async def fake_search(query, client=None):
        return []

    monkeypatch.setattr(people, "search", fake_search)

    provider = FakeProvider(people._ExtractedPeople(people=[]))

    async with client_for(_no_team_page_handler()) as client:
        result = await people.find_company_people("acme.com", "Acme", provider, client)

    assert result.people == []


# --------------------------------------------------------------------------
# company-identity context for the LinkedIn fallback
# --------------------------------------------------------------------------
#
# "recall.it" (an AI knowledge base) vs. "recall.network" (an unrelated
# company): company_name("recall.it") is the single generic word "Recall",
# and a name-only LinkedIn search for that has no way to tell the two apart.
# The fix isn't a smarter query - it's giving the extraction LLM the
# homepage's own scraped title/description as independent signal, and
# telling it to skip a profile that doesn't match. These tests cover the
# plumbing (the context reaches the prompt); a real LLM call is what
# actually does the disambiguating, and isn't something a unit test can
# exercise.


def _homepage_result(**overrides) -> HomepageResult:
    values = {
        "url": "https://recall.it/",
        "final_url": "https://recall.it/",
        "status_code": 200,
        "title": "Recall - Your AI Knowledge Base",
        "description": "Recall turns your team's scattered docs into a searchable knowledge base.",
    }
    values.update(overrides)
    return HomepageResult(**values)


async def test_company_context_includes_the_homepage_title_and_description():
    context = people._company_context("recall.it", "Recall", _homepage_result())

    assert "recall.it" in context
    assert "AI Knowledge Base" in context
    assert "searchable knowledge base" in context


async def test_company_context_falls_back_to_name_and_domain_without_a_homepage():
    context = people._company_context("recall.it", "Recall", None)

    assert context == "Recall (recall.it)"


async def test_linkedin_fallback_prompt_carries_the_homepage_context(monkeypatch):
    monkeypatch.setattr(people, "scrape", lambda url: _async_return("profile page"))

    async def fake_search(query, client=None):
        return [SearchHit(url="https://linkedin.com/in/someone")]

    monkeypatch.setattr(people, "search", fake_search)

    provider = FakeProvider(people._ExtractedPeople(people=[]))

    async with client_for(_no_team_page_handler()) as client:
        await people.find_company_people(
            "recall.it", "Recall", provider, client, homepage=_homepage_result()
        )

    assert "AI Knowledge Base" in provider.prompts[0]
    assert "searchable knowledge base" in provider.prompts[0]


# --------------------------------------------------------------------------
# merge and dedup
# --------------------------------------------------------------------------


async def test_tier1_wins_on_name_collision(monkeypatch):
    monkeypatch.setattr(people, "scrape", lambda url: _async_return("page"))

    async def fake_search(query, client=None):
        return [SearchHit(url="https://linkedin.com/in/jane-doe")]

    monkeypatch.setattr(people, "search", fake_search)

    provider = FakeProvider(
        [
            people._ExtractedPeople(
                people=[
                    people._ExtractedPerson(
                        name="Jane Doe", role_category=PersonRole.founder, email="jane@acme.com"
                    )
                ]
            ),
            people._ExtractedPeople(
                people=[people._ExtractedPerson(name="jane doe", role_category=PersonRole.founder)]
            ),
        ]
    )

    async with client_for(_team_page_only_handler()) as client:
        result = await people.find_company_people("acme.com", "Acme", provider, client)

    assert len(result.people) == 1
    assert result.people[0].email == "jane@acme.com"
    assert result.people[0].source == "team-page"


async def test_dedups_case_insensitive_within_team_page(monkeypatch):
    monkeypatch.setattr(people, "scrape", lambda url: _async_return("page"))

    async def fake_search(query, client=None):
        return []

    monkeypatch.setattr(people, "search", fake_search)

    provider = FakeProvider(
        people._ExtractedPeople(
            people=[
                people._ExtractedPerson(name="Jane Doe", role_category=PersonRole.founder),
                people._ExtractedPerson(name="jane doe", role_category=PersonRole.founder),
                people._ExtractedPerson(name="John Smith", role_category=PersonRole.executive),
            ]
        )
    )

    async with client_for(_team_page_only_handler()) as client:
        result = await people.find_company_people("acme.com", "Acme", provider, client)

    assert [p.name for p in result.people] == ["Jane Doe", "John Smith"]
