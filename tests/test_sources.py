"""Per-source extraction: what each platform publishes, and what we keep.

Every test drives a real httpx.AsyncClient over a MockTransport, so the
source code under test is exercised exactly as it runs in production - only
the socket is fake. Response shapes are copied from the live APIs.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.services.sources import ashby, greenhouse, lever
from app.services.sources.base import SAMPLE_ROLES_LIMIT, SourceContext

pytestmark = pytest.mark.asyncio


def client_for(payload, status: int = 200) -> httpx.AsyncClient:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=payload)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def ctx_for(client: httpx.AsyncClient) -> SourceContext:
    return SourceContext(domain="acme.com", slug="acme", company_name="Acme", client=client)


async def run(source, payload, status: int = 200):
    async with client_for(payload, status) as client:
        return await source.fetch(ctx_for(client))


# --------------------------------------------------------------------------
# greenhouse


GREENHOUSE_JOB = {
    "id": 5364702004,
    "title": "Account Executive",
    "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/5364702004",
    "company_name": "Acme Corp",
    "location": {"name": "Berlin, Germany"},
    "first_published": "2024-11-01T06:05:10-04:00",
    "updated_at": "2026-07-22T05:37:08-04:00",
}


async def test_greenhouse_captures_the_detail_the_api_returns():
    result = await run(greenhouse.source, {"jobs": [GREENHOUSE_JOB]})

    assert result is not None
    assert result.company_name == "Acme Corp"
    posting = result.role_postings[0]
    assert posting.external_id == "5364702004"
    assert posting.location == "Berlin, Germany"
    assert posting.url == "https://job-boards.greenhouse.io/acme/jobs/5364702004"


async def test_greenhouse_dates_a_role_from_first_published_not_updated_at():
    """updated_at moves on any edit, so it reports every role as days old."""
    result = await run(greenhouse.source, {"jobs": [GREENHOUSE_JOB]})

    assert result.role_postings[0].posted_at.year == 2024


async def test_greenhouse_skips_a_job_with_no_title():
    result = await run(greenhouse.source, {"jobs": [{"id": 1, "location": {}}]})

    assert result is None


async def test_greenhouse_strips_html_from_the_job_content_into_sample_descriptions():
    job = {**GREENHOUSE_JOB, "content": "<p>Requires <b>Python</b> and PostgreSQL.</p>"}
    result = await run(greenhouse.source, {"jobs": [job]})

    assert result.sample_role_descriptions == ["Account Executive: Requires Python and PostgreSQL."]


async def test_greenhouse_omits_a_posting_with_no_content_from_sample_descriptions():
    result = await run(greenhouse.source, {"jobs": [GREENHOUSE_JOB]})

    assert result.sample_role_descriptions == []


# --------------------------------------------------------------------------
# lever


LEVER_JOB = {
    "id": "890b2c0f-f46f-4a4b-bb73-3a6af6e0edd5",
    "text": "Advertising Sales Lead",
    "hostedUrl": "https://jobs.lever.co/acme/890b2c0f",
    "createdAt": 1784569799619,
    "workplaceType": "remote",
    "categories": {
        "commitment": "Permanent",
        "department": "Advertising",
        "location": "London",
    },
}


async def test_lever_reads_categories_and_epoch_millis():
    result = await run(lever.source, [LEVER_JOB])

    posting = result.role_postings[0]
    assert posting.location == "London"
    assert posting.department == "Advertising"
    assert posting.employment_type == "Permanent"
    assert posting.remote is True
    assert posting.posted_at == datetime.fromtimestamp(1784569799619 / 1000, tz=UTC)


async def test_lever_marks_a_hybrid_role_as_not_remote():
    result = await run(lever.source, [{**LEVER_JOB, "workplaceType": "hybrid"}])

    assert result.role_postings[0].remote is False


async def test_lever_leaves_remote_unknown_when_the_field_is_absent():
    job = {k: v for k, v in LEVER_JOB.items() if k != "workplaceType"}
    result = await run(lever.source, [job])

    assert result.role_postings[0].remote is None


async def test_lever_prefers_description_plain_over_html_description():
    job = {
        **LEVER_JOB,
        "description": "<p>ignored</p>",
        "descriptionPlain": "Requires Node.js and Redis.",
    }
    result = await run(lever.source, [job])

    assert result.sample_role_descriptions == [
        "Advertising Sales Lead: Requires Node.js and Redis."
    ]


async def test_lever_falls_back_to_html_description_when_plain_is_absent():
    job = {**LEVER_JOB, "description": "<p>Requires Go and Kafka.</p>"}
    result = await run(lever.source, [job])

    assert result.sample_role_descriptions == ["Advertising Sales Lead: Requires Go and Kafka."]


# --------------------------------------------------------------------------
# ashby


ASHBY_JOB = {
    "id": "3f190a45-7810-47f9-b77d-169b806ea266",
    "title": "Backend Engineer",
    "department": "Engineering",
    "employmentType": "FullTime",
    "location": "Remote (EMEA)",
    "publishedAt": "2026-08-17T07:35:07.088+00:00",
    "isListed": True,
    "isRemote": True,
    "jobUrl": "https://jobs.ashbyhq.com/acme/3f190a45",
}


async def test_ashby_captures_the_detail_the_api_returns():
    result = await run(ashby.source, {"jobs": [ASHBY_JOB]})

    posting = result.role_postings[0]
    assert posting.external_id == "3f190a45-7810-47f9-b77d-169b806ea266"
    assert posting.location == "Remote (EMEA)"
    assert posting.remote is True
    assert posting.employment_type == "FullTime"
    assert posting.posted_at.month == 8


async def test_ashby_drops_an_unlisted_posting():
    """isListed false is confidential, and must not reach a public board."""
    result = await run(
        ashby.source,
        {"jobs": [ASHBY_JOB, {**ASHBY_JOB, "id": "b", "title": "Secret", "isListed": False}]},
    )

    assert [p.title for p in result.role_postings] == ["Backend Engineer"]
    assert result.open_roles == 1


async def test_ashby_returns_nothing_when_every_posting_is_unlisted():
    result = await run(ashby.source, {"jobs": [{**ASHBY_JOB, "isListed": False}]})

    assert result is None


async def test_ashby_strips_html_from_description_html_into_sample_descriptions():
    job = {**ASHBY_JOB, "descriptionHtml": "<p>Requires Kubernetes and Terraform.</p>"}
    result = await run(ashby.source, {"jobs": [job]})

    assert result.sample_role_descriptions == [
        "Backend Engineer: Requires Kubernetes and Terraform."
    ]


# --------------------------------------------------------------------------
# shared behaviour


def _dated_ashby_jobs(count: int):
    return [
        {
            **ASHBY_JOB,
            "id": f"id-{i}",
            "title": f"Role {i}",
            # Later index, older role.
            "publishedAt": f"2026-0{1 + (i % 8)}-01T00:00:00+00:00",
        }
        for i in range(count)
    ]


async def test_postings_come_back_most_recent_first():
    jobs = [
        {**ASHBY_JOB, "id": "old", "title": "Old", "publishedAt": "2025-01-01T00:00:00+00:00"},
        {**ASHBY_JOB, "id": "new", "title": "New", "publishedAt": "2026-08-01T00:00:00+00:00"},
    ]
    result = await run(ashby.source, {"jobs": jobs})

    assert [p.title for p in result.role_postings] == ["New", "Old"]


async def test_an_undated_posting_sorts_last_rather_than_being_dropped():
    jobs = [
        {**ASHBY_JOB, "id": "undated", "title": "Undated", "publishedAt": None},
        {**ASHBY_JOB, "id": "dated", "title": "Dated", "publishedAt": "2026-08-01T00:00:00+00:00"},
    ]
    result = await run(ashby.source, {"jobs": jobs})

    assert [p.title for p in result.role_postings] == ["Dated", "Undated"]


async def test_sample_roles_is_capped_while_open_roles_counts_them_all():
    """The board takes every posting; sample_roles is a summary for the
    company card and the synthesis prompt."""
    result = await run(ashby.source, {"jobs": _dated_ashby_jobs(40)})

    assert result.open_roles == 40
    assert len(result.role_postings) == 40
    assert len(result.sample_roles) == SAMPLE_ROLES_LIMIT


async def test_sample_role_descriptions_never_exceeds_the_sample_cap():
    jobs = [
        {**job, "descriptionHtml": f"<p>Requires skill {job['id']}.</p>"}
        for job in _dated_ashby_jobs(40)
    ]
    result = await run(ashby.source, {"jobs": jobs})

    assert len(result.sample_role_descriptions) == SAMPLE_ROLES_LIMIT
