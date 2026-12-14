"""Recently funded companies that fit the person (services/funded_companies.py):
sourcing's funding index behind httpx.MockTransport, the person's own fit
rules on each company's open roles. Every company is synthetic."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.models.company import Company
from app.models.profile import Profile
from app.services import funded_companies
from app.services import sourcing_client as sc
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

TODAY = datetime.now(UTC).date()


def role(title: str, locations: list[str], **fields: Any) -> dict[str, Any]:
    return {
        "title": title,
        "url": f"https://boards.example.com/{title.replace(' ', '-').lower()}",
        "locations": locations,
        "posted_at": (datetime.now(UTC) - timedelta(days=5)).isoformat(),
        **fields,
    }


def funding(
    domain: str, days_ago: int, roles: list[dict[str, Any]], **fields: Any
) -> dict[str, Any]:
    return {
        "round_id": "00000000-0000-0000-0000-000000000001",
        "domain": domain,
        "company_name": domain.split(".")[0].title(),
        "stage": "Series A",
        "amount_usd": 12_000_000,
        "announced_on": (TODAY - timedelta(days=days_ago)).isoformat(),
        "date_basis": "publication",
        "sources": [
            {
                "signal_id": "00000000-0000-0000-0000-000000000002",
                "provider": "first_party",
                "url": f"https://{domain}/blog/series-a",
                "title": "We raised a $12M Series A",
            }
        ],
        "open_roles": roles,
        **fields,
    }


def client_for(items: list[dict[str, Any]] | None, status: int = 200):
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if items is None:
            return httpx.Response(status, json={"error": {"code": "down"}})
        return httpx.Response(200, content=json.dumps({"items": items, "next_cursor": None}))

    async def tokens(*, audience: str, scope: str) -> str:
        return "t"

    async def no_sleep(_: float) -> None:
        return None

    def factory() -> sc.SourcingClient:
        return sc.SourcingClient(
            "http://127.0.0.1:8001",
            tokens,
            http=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
            sleep=no_sleep,
            max_attempts=1,
        )

    return factory, requests


async def person(db) -> Any:  # type: ignore[no-untyped-def]
    user_id = await make_user(db, f"funded-{datetime.now(UTC).timestamp()}@funded.test")
    db.add(
        Profile(
            user_id=user_id,
            first_name="Sam",
            last_name="Lee",
            email="sam@funded.test",
            phone="+10000000000",
            location="Lahore, Pakistan",
            target_roles=["Backend Engineer"],
            work_preference=["remote"],
            resume_parsed_json={
                "skills": ["Python", "PostgreSQL"],
                "work_history": [
                    {"title": "Backend Engineer", "start_date": "Jan 2021", "end_date": "Present"}
                ],
            },
        )
    )
    await db.flush()
    return user_id


async def test_funded_companies_with_a_fitting_role_newest_money_first(db_session):
    user_id = await person(db_session)
    factory, requests = client_for(
        [
            funding(
                "older.com",
                60,
                [role("Backend Engineer", ["Remote - Worldwide"], workplace_type="remote")],
            ),
            funding(
                "newer.com",
                3,
                [role("Senior Backend Engineer", ["Remote (APAC)"], workplace_type="remote")],
            ),
            funding(
                "us-only.com",
                1,
                [role("Backend Engineer", ["Remote"], country="US", workplace_type="remote")],
            ),
            funding("no-roles.com", 2, []),
        ]
    )
    found = await funded_companies.recently_funded(
        db_session,
        user_id=user_id,
        client_factory=factory,
        goal_id=await goal_id_for(db_session, user_id),
    )

    assert found.available
    assert [item.domain for item in found.items] == ["newer.com", "older.com"]
    first = found.items[0]
    assert first.best_role.title == "Senior Backend Engineer"
    assert first.best_role.fit_reason.startswith("Remote, open to Pakistan")
    assert (first.stage, first.amount_usd, first.fitting_roles) == ("Series A", 12_000_000, 1)
    assert first.sources[0].provider == "first_party"
    assert "/v1/funding-rounds" in str(requests[0].url)


async def test_a_company_the_person_closed_is_left_out(db_session):
    user_id = await person(db_session)
    db_session.add(Company(user_id=user_id, domain="closed.com", stage="rejected"))
    db_session.add(Company(user_id=user_id, domain="saved.com"))
    await db_session.flush()
    remote = [role("Backend Engineer", ["Remote - Worldwide"], workplace_type="remote")]
    factory, _ = client_for([funding("closed.com", 3, remote), funding("saved.com", 4, remote)])
    found = await funded_companies.recently_funded(
        db_session,
        user_id=user_id,
        client_factory=factory,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert [item.domain for item in found.items] == ["saved.com"]
    assert found.items[0].company_id is not None


async def test_sourcing_down_is_reported_not_an_empty_answer(db_session):
    user_id = await person(db_session)
    factory, _ = client_for(None, status=503)
    found = await funded_companies.recently_funded(
        db_session,
        user_id=user_id,
        client_factory=factory,
        goal_id=await goal_id_for(db_session, user_id),
    )
    assert (found.available, found.items) == (False, [])
