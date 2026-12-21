"""Email trust through the people upsert and enrichment, on the real test
database: a weaker run never downgrades a stored address, and the fields
describing the address move with it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.db import people as people_db
from app.models.company import Company
from app.schemas.dossier import EmailStatus, Person, PersonRole
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio

CHECKED = datetime(2026, 11, 1, tzinfo=UTC)


async def _company(db_session, user_id):
    company = Company(user_id=user_id, domain="acme.com")
    db_session.add(company)
    await db_session.flush()
    return company


def _jane(**fields) -> Person:
    base = {
        "name": "Jane Doe",
        "role_category": PersonRole.founder,
        "title": "CEO",
        "source": "team-page",
    }
    return Person(**{**base, **fields})


async def _upsert(db_session, owner, company, person):
    [row] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[person],
        goal_id=await goal_id_for(db_session, owner),
    )
    return row


async def test_an_address_from_the_companys_page_is_stored_as_published(db_session):
    owner = await make_user(db_session, "published@trust.test")
    company = await _company(db_session, owner)

    row = await _upsert(db_session, owner, company, _jane(email="jane@acme.com"))

    assert row.email_status == "published"


async def test_an_address_from_another_source_without_a_status_is_unknown(db_session):
    owner = await make_user(db_session, "unknown@trust.test")
    company = await _company(db_session, owner)

    row = await _upsert(
        db_session, owner, company, _jane(email="jane@acme.com", source="linkedin-search")
    )

    assert row.email_status == "unknown"


async def test_no_address_stores_no_trust_fields(db_session):
    owner = await make_user(db_session, "none@trust.test")
    company = await _company(db_session, owner)

    row = await _upsert(
        db_session,
        owner,
        company,
        _jane(email_status=EmailStatus.verified, email_confidence=90, email_provider="hunter"),
    )

    assert (row.email, row.email_status, row.email_confidence, row.email_provider) == (
        None,
        None,
        None,
        None,
    )


async def test_a_weaker_address_does_not_replace_a_verified_one(db_session):
    owner = await make_user(db_session, "weaker@trust.test")
    company = await _company(db_session, owner)
    await _upsert(
        db_session,
        owner,
        company,
        _jane(
            email="verified@acme.com",
            email_status=EmailStatus.verified,
            email_confidence=95,
            email_provider="hunter",
            email_checked_at=CHECKED,
            source="team-page+hunter",
        ),
    )

    row = await _upsert(
        db_session,
        owner,
        company,
        _jane(
            email="guess@acme.com",
            email_status=EmailStatus.unverified,
            email_confidence=30,
            email_provider="apollo",
            email_checked_at=CHECKED + timedelta(days=1),
            source="linkedin-search+apollo",
        ),
    )

    assert row.email == "verified@acme.com"
    assert (row.email_status, row.email_confidence, row.email_provider) == (
        "verified",
        95,
        "hunter",
    )
    assert row.email_checked_at == CHECKED
    assert row.source == "team-page+hunter"


async def test_a_stronger_address_replaces_a_weaker_one_and_its_fields_move_with_it(db_session):
    owner = await make_user(db_session, "stronger@trust.test")
    company = await _company(db_session, owner)
    await _upsert(
        db_session,
        owner,
        company,
        _jane(
            email="old@acme.com",
            email_status=EmailStatus.unverified,
            email_confidence=20,
            email_provider="apollo",
            email_checked_at=CHECKED,
            source="team-page+apollo",
        ),
    )

    row = await _upsert(
        db_session,
        owner,
        company,
        _jane(
            email="new@acme.com",
            email_status=EmailStatus.verified,
            email_confidence=97,
            email_provider="hunter",
            email_checked_at=CHECKED + timedelta(days=2),
            source="team-page+hunter",
        ),
    )

    assert row.email == "new@acme.com"
    assert (row.email_status, row.email_confidence, row.email_provider) == (
        "verified",
        97,
        "hunter",
    )
    assert row.email_checked_at == CHECKED + timedelta(days=2)
    assert row.source == "team-page+hunter"


async def test_an_equally_trusted_address_replaces_the_stored_one(db_session):
    owner = await make_user(db_session, "equal@trust.test")
    company = await _company(db_session, owner)
    await _upsert(db_session, owner, company, _jane(email="old@acme.com"))

    row = await _upsert(db_session, owner, company, _jane(email="new@acme.com"))

    assert row.email == "new@acme.com"


async def test_a_run_that_found_no_address_keeps_the_stored_trust_fields(db_session):
    owner = await make_user(db_session, "keep@trust.test")
    company = await _company(db_session, owner)
    await _upsert(
        db_session,
        owner,
        company,
        _jane(
            email="jane@acme.com",
            email_status=EmailStatus.verified,
            email_confidence=88,
            email_provider="hunter",
            email_checked_at=CHECKED,
            source="team-page+hunter",
        ),
    )

    row = await _upsert(db_session, owner, company, _jane())

    assert row.email == "jane@acme.com"
    assert (row.email_status, row.email_confidence, row.email_provider) == (
        "verified",
        88,
        "hunter",
    )
    assert row.source == "team-page+hunter"


async def test_a_bounced_address_is_not_put_back_but_a_new_one_replaces_it(db_session):
    owner = await make_user(db_session, "bounced@trust.test")
    company = await _company(db_session, owner)
    row = await _upsert(db_session, owner, company, _jane(email="jane@acme.com"))
    await people_db.update_person(
        db_session,
        user_id=owner,
        person_id=row.id,
        values={"email_status": "bounced"},
        goal_id=await goal_id_for(db_session, owner),
    )

    again = await _upsert(db_session, owner, company, _jane(email="jane@acme.com"))
    assert (again.email, again.email_status) == ("jane@acme.com", "bounced")

    other = await _upsert(
        db_session,
        owner,
        company,
        _jane(email="jane.doe@acme.com", email_status=EmailStatus.unverified, source="hunter"),
    )
    assert (other.email, other.email_status) == ("jane.doe@acme.com", "unverified")


async def test_first_found_is_set_once_and_last_seen_always_moves(db_session):
    owner = await make_user(db_session, "seen@trust.test")
    company = await _company(db_session, owner)
    first_seen = datetime(2026, 10, 1, tzinfo=UTC)
    later = datetime(2026, 11, 20, tzinfo=UTC)

    row = await _upsert(db_session, owner, company, _jane(last_seen_at=first_seen))
    found_at = row.first_found_at
    assert found_at is not None
    assert row.last_seen_at == first_seen

    row = await _upsert(
        db_session, owner, company, _jane(last_seen_at=later, source_url="https://acme.com/team")
    )

    assert row.first_found_at == found_at
    assert row.last_seen_at == later
    assert row.source_url == "https://acme.com/team"


async def test_last_seen_defaults_to_now_when_the_source_gives_no_time(db_session):
    owner = await make_user(db_session, "now@trust.test")
    company = await _company(db_session, owner)

    row = await _upsert(db_session, owner, company, _jane())

    assert row.last_seen_at is not None
    assert abs(row.last_seen_at - datetime.now(UTC)) < timedelta(minutes=1)
