"""HTTP-level tests for the list endpoints' query parameters: that each one
reaches the service intact, and that hostile input is refused with a 422
instead of reaching the database. The service is stubbed and the database
dependency is empty, so nothing here touches Postgres (see conftest.py's
db_session note on why a real session is kept out of the ASGI transport).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio

from app.core.auth import require_user_id
from app.db.session import get_db
from app.main import app
from app.schemas.company import CompanyListResponse
from app.schemas.dossier import PersonRole
from app.schemas.people import (
    PersonCompanyGroupsResponse,
    PersonFilters,
    PersonListResponse,
    PersonSort,
    PersonStage,
    PersonSummary,
)
from app.schemas.query import MAX_PAGE_NUMBER
from app.services import companies as companies_service
from app.services import people_records as people_records_service

USER_ID = uuid.uuid4()


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[httpx.AsyncClient, None]:
    async def no_database():
        yield None

    app.dependency_overrides[require_user_id] = lambda: USER_ID
    app.dependency_overrides[get_db] = no_database
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield http
    finally:
        app.dependency_overrides.pop(require_user_id, None)
        app.dependency_overrides.pop(get_db, None)


def _stub(monkeypatch, module, name, result):
    calls: list[dict] = []

    async def fake(*args, **kwargs):
        calls.append(kwargs)
        return result

    monkeypatch.setattr(module, name, fake)
    return calls


async def test_people_list_passes_every_query_parameter_to_the_service(client, monkeypatch):
    empty = PersonListResponse(items=[], page=2, page_size=10, total=0)
    calls = _stub(monkeypatch, people_records_service, "list_people", empty)
    company_id = uuid.uuid4()

    response = await client.get(
        "/api/people",
        params={
            "stage": "contacted",
            "search": "jane",
            "role": "recruiter",
            "company_id": str(company_id),
            "has_email": "true",
            "contacted_before": "2026-01-01T00:00:00Z",
            "sort": "name_asc",
            "page": 2,
            "page_size": 10,
        },
    )

    assert response.status_code == 200
    assert calls == [
        {
            "user_id": USER_ID,
            "stage": PersonStage.contacted,
            "page": 2,
            "page_size": 10,
            "filters": PersonFilters(search="jane", company_id=company_id, has_email=True),
            "role": PersonRole.recruiter,
            "contacted_before": datetime(2026, 1, 1, tzinfo=UTC),
            "sort": PersonSort.name_asc,
        }
    ]


async def test_people_list_defaults_match_the_old_behavior(client, monkeypatch):
    empty = PersonListResponse(items=[], page=1, page_size=25, total=0)
    calls = _stub(monkeypatch, people_records_service, "list_people", empty)

    response = await client.get("/api/people")

    assert response.status_code == 200
    assert calls[0]["filters"] == PersonFilters()
    assert calls[0]["sort"] == PersonSort.updated_desc
    assert calls[0]["stage"] is None


async def test_summary_is_not_read_as_a_person_id(client, monkeypatch):
    summary = PersonSummary(
        by_role={role: 0 for role in PersonRole}, by_stage={stage: 0 for stage in PersonStage}
    )
    calls = _stub(monkeypatch, people_records_service, "summarize_people", summary)

    response = await client.get("/api/people/summary", params={"search": "x"})

    assert response.status_code == 200
    assert calls == [{"user_id": USER_ID, "filters": PersonFilters(search="x")}]


async def test_by_company_passes_its_parameters_to_the_service(client, monkeypatch):
    empty = PersonCompanyGroupsResponse(items=[], page=3, page_size=5, total=0)
    calls = _stub(monkeypatch, people_records_service, "list_people_by_company", empty)

    response = await client.get(
        "/api/people/by-company",
        params={"search": "acme", "role": "hr", "has_email": "false", "page": 3, "page_size": 5},
    )

    assert response.status_code == 200
    assert calls == [
        {
            "user_id": USER_ID,
            "filters": PersonFilters(search="acme", has_email=False),
            "role": PersonRole.hr,
            "page": 3,
            "page_size": 5,
        }
    ]


async def test_companies_list_passes_is_hiring_to_the_service(client, monkeypatch):
    empty = CompanyListResponse(items=[], page=1, page_size=25, total=0)
    calls = _stub(monkeypatch, companies_service, "list_companies", empty)

    response = await client.get("/api/companies", params={"is_hiring": "true", "search": "x"})

    assert response.status_code == 200
    assert calls[0]["is_hiring"] is True
    assert calls[0]["search"] == "x"


async def test_the_largest_allowed_page_number_is_accepted(client, monkeypatch):
    empty = PersonListResponse(items=[], page=MAX_PAGE_NUMBER, page_size=25, total=0)
    _stub(monkeypatch, people_records_service, "list_people", empty)

    response = await client.get("/api/people", params={"page": MAX_PAGE_NUMBER})

    assert response.status_code == 200


REFUSED = [
    "/api/people?search=a%00b",
    "/api/people?page=99999999999999999999",
    "/api/people?page_size=101",
    "/api/people?role=ceo",
    "/api/people?sort=nope",
    "/api/people?company_id=notauuid",
    "/api/people?has_email=maybe",
    "/api/people?contacted_before=notadate",
    "/api/people?search=" + "a" * 254,
    "/api/people/summary?search=a%00b",
    "/api/people/by-company?search=a%00b",
    "/api/people/by-company?page=99999999999999999999",
    "/api/people/by-company?page_size=51",
    "/api/companies?search=a%00b",
    "/api/companies?page=99999999999999999999",
    "/api/companies?is_hiring=maybe",
]


@pytest.mark.parametrize("url", REFUSED)
async def test_hostile_or_malformed_input_is_refused_before_the_service(client, url):
    response = await client.get(url)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_list_endpoints_require_a_login(client):
    app.dependency_overrides.pop(require_user_id)

    response = await client.get("/api/people/summary")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_token"
