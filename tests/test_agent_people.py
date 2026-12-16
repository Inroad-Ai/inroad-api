"""When a company's own site names nobody, a project asks to look people up
with the user's own Hunter key (and Apollo or Hunter for the email), within
their monthly lookup cap. Without a key it says so, and nothing is spent."""

from __future__ import annotations

from app.core.errors import AppError
from app.services import agent_tools
from app.services import contacts as contacts_service
from app.services.connectors import enrichment
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner
from tests.test_today import _company


async def _no_contact(db, owner, domain: str) -> None:
    from sqlalchemy import update

    from app.models.company import Company

    await db.execute(
        update(Company)
        .where(Company.user_id == owner, Company.domain == domain)
        .values(primary_contact_id=None)
    )
    await db.commit()


async def _keys(monkeypatch, keys: dict[str, str]) -> None:
    async def resolve(db, *, user_id):
        return keys

    monkeypatch.setattr(enrichment, "resolve_credentials", resolve)


async def test_without_hunter_nothing_is_looked_up(db_session, monkeypatch):
    await _keys(monkeypatch, {})
    owner = await _owner(db_session, "nokey@people.test")
    goal_id = await goal_id_for(db_session, owner)
    rows = await agent_tools.find_people(
        db_session, user_id=owner, goal_id=goal_id, domains=["a.com"]
    )
    assert [(r.domain, r.outcome) for r in rows] == [("a.com", "no_key")]


async def test_people_are_looked_up_only_where_no_one_was_picked(db_session, monkeypatch):
    await _keys(monkeypatch, {"hunter": "hk"})
    owner = await _owner(db_session, "lookup@people.test")
    goal_id = await goal_id_for(db_session, owner)
    await _company(db_session, owner, "picked.com")  # research already found someone
    await _company(db_session, owner, "empty.com")
    looked: list[str] = []

    async def find_more(db, *, user_id, goal_id, company_id):
        from app.db import companies as companies_db

        company = await companies_db.get_company(
            db, user_id=user_id, company_id=company_id, goal_id=goal_id
        )
        looked.append(company.domain)

    async def no_email(db, *, user_id, goal_id, company_id):
        return None

    await _no_contact(db_session, owner, "empty.com")
    monkeypatch.setattr(contacts_service, "find_more_contacts", find_more)
    monkeypatch.setattr(contacts_service, "enrich_first_pick", no_email)

    rows = await agent_tools.find_people(
        db_session, user_id=owner, goal_id=goal_id, domains=["picked.com", "empty.com"]
    )

    assert looked == ["empty.com"]
    assert {r.domain: r.outcome for r in rows} == {
        "picked.com": "had_contact",
        "empty.com": "no_one",
    }


async def test_the_monthly_cap_stops_lookups_and_says_so(db_session, monkeypatch):
    await _keys(monkeypatch, {"hunter": "hk"})
    owner = await _owner(db_session, "cap@people.test")
    goal_id = await goal_id_for(db_session, owner)
    await _company(db_session, owner, "c.com")
    await _no_contact(db_session, owner, "c.com")

    async def capped(db, **kwargs):
        raise AppError("enrichment_cap_reached", "used up", status_code=429)

    monkeypatch.setattr(contacts_service, "find_more_contacts", capped)
    rows = await agent_tools.find_people(
        db_session, user_id=owner, goal_id=goal_id, domains=["c.com"]
    )
    assert [r.outcome for r in rows] == ["cap_reached"]
