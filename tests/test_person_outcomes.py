"""What the user learns reaching a person (bounced, wrong person, no reply):
the log, and the effect on who is picked and which address is used. Real
test database; providers mocked at the lookup boundary."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.errors import AppError
from app.db import people as people_db
from app.db import profiles as profiles_db
from app.models.person_outcome import PersonOutcome
from app.schemas.dossier import (
    CompanyDossier,
    CompanyProfile,
    HiringResult,
    PeopleResult,
    Person,
    PersonRole,
    RolePosting,
)
from app.schemas.people import PersonOutcomeValue
from app.services import companies as companies_service
from app.services import contacts as contacts_service
from app.services import people_records as people_records_service
from app.services import person_outcomes as outcomes_service
from app.services.connectors.contact_match import ContactMatch
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio

BOUNCED = PersonOutcomeValue.bounced
WRONG = PersonOutcomeValue.wrong_person
NO_REPLY = PersonOutcomeValue.no_reply

TEAM = [
    Person(
        name="Ada Founder",
        role_category=PersonRole.founder,
        title="Founder & CEO",
        source="company-site",
        email="ada@acme.com",
    ),
    Person(
        name="Cara Lead",
        role_category=PersonRole.executive,
        title="Head of Engineering",
        source="company-site",
    ),
]


def _dossier() -> CompanyDossier:
    return CompanyDossier(
        domain="acme.com",
        hiring=HiringResult(
            is_hiring=True,
            role_postings=[RolePosting(title="Backend Engineer", url="https://boards.example/1")],
        ),
        people=PeopleResult(people=TEAM),
        profile=CompanyProfile(company_size="11-50 employees"),
    )


async def _owner(db_session, email: str):
    owner = await make_user(db_session, email)
    await profiles_db.upsert_profile(
        db_session,
        user_id=owner,
        values={
            "first_name": "Test",
            "last_name": "User",
            "email": email,
            "phone": "+920000000",
            "target_roles": ["Backend Engineer"],
            "work_preference": ["remote"],
            "location": "Lahore, Pakistan",
            "resume_parsed_json": {"skills": []},
        },
    )
    return owner


async def _setup(db_session, email: str):
    owner = await _owner(db_session, email)
    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )
    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    people = {person.name: person for person in detail.people}
    return owner, company, people


async def _log(db_session, person_id) -> list[PersonOutcome]:
    result = await db_session.execute(
        select(PersonOutcome).where(PersonOutcome.person_id == person_id)
    )
    return list(result.scalars().all())


async def _picks(db_session, owner, company):
    rows = await people_db.list_people_for_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    return [
        row.name
        for row in sorted((r for r in rows if r.contact_rank), key=lambda r: r.contact_rank)
    ]


async def test_a_bounce_marks_the_address_and_logs_the_source_snapshot(db_session):
    owner, _company, people = await _setup(db_session, "bounce@outcomes.test")
    ada = people["Ada Founder"]
    assert ada.email_status == "published"

    updated = await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=BOUNCED,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert (updated.outcome, updated.email_status) == ("bounced", "bounced")
    assert updated.outcome_at is not None
    [entry] = await _log(db_session, ada.id)
    assert entry.user_id == owner
    assert (entry.outcome, entry.source, entry.email_status) == (
        "bounced",
        "company-site",
        "published",
    )
    assert (entry.contact_rank, entry.contact_fallback) == (1, False)


async def test_clearing_a_bounce_restores_the_earlier_status_and_logs_nothing_more(db_session):
    owner, _company, people = await _setup(db_session, "unbounce@outcomes.test")
    ada = people["Ada Founder"]
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=BOUNCED,
        goal_id=await goal_id_for(db_session, owner),
    )

    cleared = await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=None,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert (cleared.outcome, cleared.outcome_at, cleared.email_status) == (None, None, "published")
    assert len(await _log(db_session, ada.id)) == 1


async def test_clearing_when_there_is_no_outcome_changes_nothing(db_session):
    owner, _company, people = await _setup(db_session, "noop@outcomes.test")
    ada = people["Ada Founder"]

    result = await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=None,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert (result.outcome, result.email_status) == (None, "published")
    assert await _log(db_session, ada.id) == []


async def test_setting_the_same_outcome_again_logs_it_once(db_session):
    owner, _company, people = await _setup(db_session, "twice@outcomes.test")
    ada = people["Ada Founder"]

    for _ in range(2):
        await outcomes_service.set_outcome(
            db_session,
            user_id=owner,
            person_id=ada.id,
            outcome=NO_REPLY,
            goal_id=await goal_id_for(db_session, owner),
        )

    assert len(await _log(db_session, ada.id)) == 1


async def test_no_reply_only_records(db_session):
    owner, company, people = await _setup(db_session, "noreply@outcomes.test")
    ada = people["Ada Founder"]

    updated = await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=NO_REPLY,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert (updated.outcome, updated.email_status, updated.contact_rank) == (
        "no_reply",
        "published",
        1,
    )
    assert await _picks(db_session, owner, company) == ["Ada Founder", "Cara Lead"]


async def test_changing_from_a_bounce_to_another_outcome_restores_the_status(db_session):
    owner, _company, people = await _setup(db_session, "switch@outcomes.test")
    ada = people["Ada Founder"]
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=BOUNCED,
        goal_id=await goal_id_for(db_session, owner),
    )

    updated = await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=NO_REPLY,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert (updated.outcome, updated.email_status) == ("no_reply", "published")
    entries = await _log(db_session, ada.id)
    assert sorted(e.outcome for e in entries) == ["bounced", "no_reply"]


async def test_a_bounce_on_a_person_without_an_address_only_records(db_session):
    owner, _company, people = await _setup(db_session, "noaddr@outcomes.test")
    cara = people["Cara Lead"]

    updated = await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=cara.id,
        outcome=BOUNCED,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert (updated.outcome, updated.email_status) == ("bounced", None)


async def test_the_wrong_person_is_dropped_and_the_next_alternative_picked_at_once(db_session):
    owner, company, people = await _setup(db_session, "wrong@outcomes.test")
    ada = people["Ada Founder"]
    assert await _picks(db_session, owner, company) == ["Ada Founder", "Cara Lead"]

    updated = await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=WRONG,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert updated.outcome == "wrong_person"
    assert (updated.contact_rank, updated.contact_reason) == (None, None)
    assert await _picks(db_session, owner, company) == ["Cara Lead"]
    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert detail.primary_contact.name == "Cara Lead"


async def test_a_wrong_person_stays_out_of_later_research(db_session):
    owner, company, people = await _setup(db_session, "stayout@outcomes.test")
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=people["Ada Founder"].id,
        outcome=WRONG,
        goal_id=await goal_id_for(db_session, owner),
    )

    await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )

    assert await _picks(db_session, owner, company) == ["Cara Lead"]


async def test_clearing_wrong_person_makes_them_eligible_again(db_session):
    owner, company, people = await _setup(db_session, "undo@outcomes.test")
    ada = people["Ada Founder"]
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=WRONG,
        goal_id=await goal_id_for(db_session, owner),
    )

    cleared = await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=None,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert cleared.outcome is None
    assert await _picks(db_session, owner, company) == ["Ada Founder", "Cara Lead"]


async def test_picking_again_never_clears_an_outcome(db_session):
    owner, company, people = await _setup(db_session, "keepoutcome@outcomes.test")
    ada, cara = people["Ada Founder"], people["Cara Lead"]
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=cara.id,
        outcome=NO_REPLY,
        goal_id=await goal_id_for(db_session, owner),
    )
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=BOUNCED,
        goal_id=await goal_id_for(db_session, owner),
    )

    await people_db.set_contact_picks(
        db_session,
        user_id=owner,
        company_id=company.id,
        picks=[(cara.id, "reason")],
        goal_id=await goal_id_for(db_session, owner),
    )
    await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )

    rows = {
        row.name: row
        for row in await people_db.list_people_for_company(
            db_session,
            user_id=owner,
            company_id=company.id,
            goal_id=await goal_id_for(db_session, owner),
        )
    }
    assert (rows["Cara Lead"].outcome, rows["Cara Lead"].outcome_at is not None) == (
        "no_reply",
        True,
    )
    assert (rows["Ada Founder"].outcome, rows["Ada Founder"].email_status) == (
        "bounced",
        "bounced",
    )


async def test_a_bounced_address_is_not_what_the_first_pick_keeps(db_session, monkeypatch):
    owner, company, people = await _setup(db_session, "firstpick@outcomes.test")
    ada = people["Ada Founder"]
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=BOUNCED,
        goal_id=await goal_id_for(db_session, owner),
    )
    looked_up: list[str] = []

    async def credentials(_db, *, user_id):
        return {"hunter": "user-key"}

    async def find_contact_info(_db, *, user_id, name, organization_name, domain):
        looked_up.append(name)
        return ContactMatch(email="ada.founder@acme.com", linkedin_url=None), "hunter"

    monkeypatch.setattr(contacts_service.enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(people_records_service, "find_contact_info", find_contact_info)

    await contacts_service.enrich_first_pick(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert looked_up == ["Ada Founder"]
    row = await people_db.get_person(
        db_session, user_id=owner, person_id=ada.id, goal_id=await goal_id_for(db_session, owner)
    )
    assert (row.email, row.email_status, row.email_provider) == (
        "ada.founder@acme.com",
        "unknown",
        "hunter",
    )


async def test_a_lookup_that_returns_the_bounced_address_does_not_put_it_back(
    db_session, monkeypatch
):
    owner, _company, people = await _setup(db_session, "same@outcomes.test")
    ada = people["Ada Founder"]
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=BOUNCED,
        goal_id=await goal_id_for(db_session, owner),
    )

    async def find_contact_info(_db, *, user_id, name, organization_name, domain):
        return ContactMatch(email="ada@acme.com", linkedin_url=None), "hunter"

    monkeypatch.setattr(people_records_service, "find_contact_info", find_contact_info)

    result = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=ada.id, goal_id=await goal_id_for(db_session, owner)
    )

    assert result.found is False
    assert (result.person.email, result.person.email_status) == ("ada@acme.com", "bounced")


async def test_someone_elses_person_is_not_found(db_session):
    _owner_id, _company, people = await _setup(db_session, "mine@outcomes.test")
    stranger = await make_user(db_session, "stranger@outcomes.test")

    with pytest.raises(AppError) as exc_info:
        await outcomes_service.set_outcome(
            db_session,
            user_id=stranger,
            person_id=people["Ada Founder"].id,
            outcome=BOUNCED,
            goal_id=await goal_id_for(db_session, stranger),
        )

    assert exc_info.value.status_code == 404
    count = await db_session.scalar(select(func.count()).select_from(PersonOutcome))
    assert count == 0


async def _primary_name(db_session, owner, company) -> str | None:
    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    return detail.primary_contact.name if detail.primary_contact else None


async def test_clearing_wrong_person_restores_the_primary_contact(db_session):
    owner, company, people = await _setup(db_session, "restore@outcomes.test")
    ada = people["Ada Founder"]
    assert await _primary_name(db_session, owner, company) == "Ada Founder"
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=WRONG,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert await _primary_name(db_session, owner, company) == "Cara Lead"
    [logged] = await _log(db_session, ada.id)
    assert logged.was_primary is True

    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=None,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert await _primary_name(db_session, owner, company) == "Ada Founder"
    assert await _picks(db_session, owner, company) == ["Ada Founder", "Cara Lead"]


async def test_clearing_wrong_person_keeps_a_primary_the_user_chose(db_session):
    owner, company, people = await _setup(db_session, "kept@outcomes.test")
    ada, cara = people["Ada Founder"], people["Cara Lead"]
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=WRONG,
        goal_id=await goal_id_for(db_session, owner),
    )
    # Set as contact on someone the picker does not rank first.
    other = Person(name="Dan Hire", role_category=PersonRole.hr, title="Recruiter", source="x")
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[other],
        goal_id=await goal_id_for(db_session, owner),
    )
    rows = await people_db.list_people_for_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    dan = next(row for row in rows if row.name == "Dan Hire")
    assert dan.contact_rank != 1 and cara.id != dan.id
    await people_records_service.set_primary_contact(
        db_session,
        user_id=owner,
        company_id=company.id,
        person_id=dan.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=ada.id,
        outcome=None,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert await _primary_name(db_session, owner, company) == "Dan Hire"


async def test_a_person_who_was_not_primary_is_not_made_primary_on_clearing(db_session):
    owner, company, people = await _setup(db_session, "notprimary@outcomes.test")
    cara = people["Cara Lead"]
    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=cara.id,
        outcome=WRONG,
        goal_id=await goal_id_for(db_session, owner),
    )
    [logged] = await _log(db_session, cara.id)
    assert logged.was_primary is False

    await outcomes_service.set_outcome(
        db_session,
        user_id=owner,
        person_id=cara.id,
        outcome=None,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert await _primary_name(db_session, owner, company) == "Ada Founder"
