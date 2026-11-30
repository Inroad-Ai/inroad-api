"""The shapes the web client is generated from."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def schema() -> dict:
    with TestClient(app) as client:
        return client.get("/openapi.json").json()


def _response_ref(schema: dict, path: str, method: str) -> str:
    content = schema["paths"][path][method]["responses"]
    ok = content.get("200") or content["201"]
    return ok["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[1]


def test_the_outcome_route_takes_a_nullable_outcome_and_returns_the_person(schema):
    operation = schema["paths"]["/api/people/{person_id}/outcome"]["post"]
    body = schema["components"]["schemas"]["PersonOutcomeUpdate"]

    assert _response_ref(schema, "/api/people/{person_id}/outcome", "post") == "PersonOut"
    assert body["required"] == ["outcome"]
    assert operation["requestBody"]["required"] is True
    options = body["properties"]["outcome"]["anyOf"]
    assert {"type": "null"} in options


def test_the_outcome_values_are_the_three_allowed(schema):
    values = schema["components"]["schemas"]["PersonOutcomeValue"]["enum"]
    assert values == ["bounced", "wrong_person", "no_reply"]


def test_a_person_carries_its_trust_and_outcome_fields(schema):
    properties = schema["components"]["schemas"]["PersonOut"]["properties"]
    for name in (
        "email_status",
        "email_confidence",
        "email_provider",
        "email_checked_at",
        "source_url",
        "first_found_at",
        "last_seen_at",
        "outcome",
        "outcome_at",
    ):
        assert name in properties
    assert schema["components"]["schemas"]["EmailStatus"]["enum"] == [
        "published",
        "verified",
        "accept_all",
        "unverified",
        "guessed",
        "bounced",
        "unknown",
    ]


def test_enrich_returns_the_person_with_a_found_flag(schema):
    assert _response_ref(schema, "/api/people/{person_id}/enrich", "post") == "PersonEnrichOut"
    enrich = schema["components"]["schemas"]["PersonEnrichOut"]
    assert "found" in enrich["required"]


def test_company_detail_has_people_status(schema):
    detail = schema["components"]["schemas"]["CompanyDetail"]["properties"]
    assert "people_status" in detail
    states = schema["components"]["schemas"]["PeopleState"]["enum"]
    assert states == [
        "found",
        "none_listed",
        "no_page",
        "not_collected",
        "suppressed",
        "failed",
    ]


def test_the_match_history_route_lists_runs_with_a_bounded_limit(schema):
    operation = schema["paths"]["/api/companies/match"]["get"]
    limit = next(p for p in operation["parameters"] if p["name"] == "limit")

    assert _response_ref(schema, "/api/companies/match", "get") == "MatchRunListResponse"
    assert (limit["schema"]["default"], limit["schema"]["minimum"], limit["schema"]["maximum"]) == (
        20,
        1,
        50,
    )
    items = schema["components"]["schemas"]["MatchRunListResponse"]["properties"]["items"]
    assert items["items"]["$ref"].endswith("/MatchRunResult")


def test_the_latest_match_documents_the_pointer(schema):
    result = schema["components"]["schemas"]["MatchRunResult"]["properties"]
    assert "last_with_matches" in result
    description = schema["paths"]["/api/companies/match/latest"]["get"]["description"]
    assert "last_with_matches" in description


def test_companies_carry_a_nullable_funding_round(schema):
    schemas = schema["components"]["schemas"]
    for name in ("CompanyOut", "CompanyDetail"):
        options = schemas[name]["properties"]["funding_round"]["anyOf"]
        assert {"$ref": "#/components/schemas/FundingRoundOut"} in options
        assert {"type": "null"} in options
    round_ = schemas["FundingRoundOut"]
    assert round_["required"] == ["label"]
    assert set(round_["properties"]) == {"label", "announced_on", "source"}
