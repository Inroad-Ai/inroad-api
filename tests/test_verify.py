"""Apply-url verification.

The case these are built around is real: Ashby's posting API returns full,
current role data for an org that has its hosted board switched off, and
builds every jobUrl anyway. Those pages answer 200 and render "Page not
found" client side, so the only thing that separates them from a live board
is whether the served html names the role.
"""

from __future__ import annotations

import httpx
import pytest

from app.schemas.dossier import ApplyUrlState, HiringResult, RolePosting
from app.services.sources.base import PerRoleUrl, SourceCapabilities
from app.services.sources.verify import resolves_to, verify_apply_urls

pytestmark = pytest.mark.asyncio

CANONICAL = SourceCapabilities(per_role_url=PerRoleUrl.canonical)
TEMPLATED = SourceCapabilities(per_role_url=PerRoleUrl.templated)
NO_ROLE_URL = SourceCapabilities(per_role_url=PerRoleUrl.none)

# What jobs.ashbyhq.com serves for an org with no hosted board: the same
# empty shell for every url, 200, role nowhere in it.
EMPTY_SHELL = "<html><head><title>Jobs</title></head><body><div id=root></div></body></html>"


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def responds(body: str, status: int = 200):
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, html=body)

    return handler


def _result(source: str = "ashby", url: str | None = "https://jobs.ashbyhq.com/acme/1"):
    return HiringResult(
        is_hiring=True,
        source=source,
        careers_url="https://jobs.ashbyhq.com/acme",
        company_careers_url="https://acme.com/careers",
        role_postings=[
            RolePosting(title="Backend Engineer", url=url),
            RolePosting(title="Designer", url=url and url.replace("/1", "/2")),
        ],
    )


# --------------------------------------------------------------------------
# resolves_to


async def test_a_page_naming_the_role_resolves():
    async with client_for(responds("<h1>Backend Engineer @ Acme</h1>")) as client:
        assert await resolves_to("https://x/1", "Backend Engineer", client) is True


async def test_a_200_that_does_not_name_the_role_does_not_resolve():
    """The status code is no help here: this is what a dead Ashby link
    actually returns."""
    async with client_for(responds(EMPTY_SHELL)) as client:
        assert await resolves_to("https://x/1", "Backend Engineer", client) is False


async def test_a_transport_failure_is_inconclusive_not_dead():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("blocked")

    async with client_for(handler) as client:
        assert await resolves_to("https://x/1", "Backend Engineer", client) is None


async def test_an_error_status_does_not_resolve():
    async with client_for(responds("gone", status=404)) as client:
        assert await resolves_to("https://x/1", "Backend Engineer", client) is False


async def test_html_entities_and_spacing_do_not_break_the_match():
    body = "<h1>Backend   Engineer &amp; Architect</h1>"
    async with client_for(responds(body)) as client:
        assert await resolves_to("https://x/1", "Backend Engineer & Architect", client) is True


async def test_a_non_english_title_matches():
    async with client_for(responds("<h1>Ingénieur Backend</h1>")) as client:
        assert await resolves_to("https://x/1", "Ingénieur Backend", client) is True


# --------------------------------------------------------------------------
# verify_apply_urls


async def test_a_rendering_board_marks_every_posting_board():
    """One posting is sampled and the verdict covers the rest, which is what
    keeps a 116 role board at one request."""
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, html="<h1>Backend Engineer</h1>")

    async with client_for(handler) as client:
        result = await verify_apply_urls(_result(), TEMPLATED, client)

    assert len(calls) == 1
    assert {p.apply_url_state for p in result.role_postings} == {ApplyUrlState.board}


async def test_a_dead_board_marks_every_posting_fallback():
    async with client_for(responds(EMPTY_SHELL)) as client:
        result = await verify_apply_urls(_result(), TEMPLATED, client)

    assert {p.apply_url_state for p in result.role_postings} == {ApplyUrlState.fallback}


async def test_verification_does_not_rewrite_any_url():
    """Recording the verdict and acting on it are separate steps."""
    before = _result()
    async with client_for(responds(EMPTY_SHELL)) as client:
        after = await verify_apply_urls(before, TEMPLATED, client)

    assert [p.url for p in after.role_postings] == [p.url for p in before.role_postings]


async def test_an_inconclusive_check_leaves_postings_unverified():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("blocked")

    async with client_for(handler) as client:
        result = await verify_apply_urls(_result(), TEMPLATED, client)

    assert {p.apply_url_state for p in result.role_postings} == {ApplyUrlState.unverified}


async def test_a_source_with_no_per_role_url_falls_back_without_a_request():
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, html="anything")

    async with client_for(handler) as client:
        result = await verify_apply_urls(
            _result(source="careers-page", url=None), NO_ROLE_URL, client
        )

    assert calls == []
    assert {p.apply_url_state for p in result.role_postings} == {ApplyUrlState.fallback}


async def test_a_canonical_board_is_sampled_too():
    """Canonical means the platform publishes a real link, not that it was
    checked. It is one request either way, so it gets checked."""
    async with client_for(responds("<h1>Backend Engineer</h1>")) as client:
        result = await verify_apply_urls(_result(source="greenhouse"), CANONICAL, client)

    assert {p.apply_url_state for p in result.role_postings} == {ApplyUrlState.board}


async def test_a_result_with_no_postings_is_returned_untouched():
    async with client_for(responds("x")) as client:
        empty = HiringResult(is_hiring=True, source="ashby")
        assert await verify_apply_urls(empty, TEMPLATED, client) is empty
