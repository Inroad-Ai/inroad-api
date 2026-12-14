"""Who to contact, chosen when research is saved, on the real test database."""

from __future__ import annotations

import httpx
import pytest

from app.core.errors import AppError
from app.db import profiles as profiles_db
from app.pipelines.state import ProfileSnapshot
from app.schemas.dossier import (
    CompanyDossier,
    CompanyProfile,
    HiringResult,
    PeopleResult,
    Person,
    PersonRole,
    PostingContact,
    RolePosting,
)
from app.services import companies as companies_service
from app.services import contacts as contacts_service
from app.services import people_records as people_records_service
from app.services.connectors import hunter
from app.services.connectors.contact_match import ContactMatch, FoundContact
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

TEAM = [
    Person(
        name="Ada Founder",
        role_category=PersonRole.founder,
        title="Founder & CEO",
        source="company-site",
    ),
    Person(
        name="Cara Lead",
        role_category=PersonRole.executive,
        title="Head of Engineering",
        source="company-site",
    ),
    Person(
        name="Eve Money", role_category=PersonRole.executive, title="CFO", source="company-site"
    ),
]


def _dossier(*, size: str = "11-50 employees", postings=None) -> CompanyDossier:
    return CompanyDossier(
        domain="acme.com",
        hiring=HiringResult(
            is_hiring=True,
            role_postings=postings
            or [RolePosting(title="Backend Engineer", url="https://boards.example/acme/1")],
        ),
        people=PeopleResult(people=TEAM),
        profile=CompanyProfile(company_size=size),
    )


async def _owner(db_session, email: str, *, skills: tuple[str, ...] = ()):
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
            "resume_parsed_json": {"skills": list(skills)},
        },
    )
    return owner


async def _detail(db_session, owner, company_id):
    return await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company_id,
        goal_id=await goal_id_for(db_session, owner),
    )


async def test_saving_research_ranks_who_to_contact_and_sets_the_primary_contact(db_session):
    owner = await _owner(db_session, "picks@contacts.test")

    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )

    detail = await _detail(db_session, owner, company.id)
    ranked = sorted((p for p in detail.people if p.contact_rank), key=lambda p: p.contact_rank)
    assert [p.name for p in ranked] == ["Ada Founder", "Cara Lead"]
    assert ranked[0].contact_reason.startswith("Founder or CEO at a small company")
    assert next(p for p in detail.people if p.name == "Eve Money").contact_rank is None
    assert detail.primary_contact is not None and detail.primary_contact.name == "Ada Founder"


async def test_someone_the_posting_names_becomes_a_saved_contact(db_session):
    owner = await _owner(db_session, "posting@contacts.test")
    posting = RolePosting(
        title="Backend Engineer",
        url="https://boards.example/acme/1",
        contacts=[
            PostingContact(
                relation="hiring_contact",
                name="Jane Doe",
                title="Hiring manager",
                email="jane@acme.com",
                excerpt="Hiring manager: Jane Doe.",
            )
        ],
    )

    company = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(postings=[posting]),
        goal_id=await goal_id_for(db_session, owner),
    )

    detail = await _detail(db_session, owner, company.id)
    jane = next(p for p in detail.people if p.name == "Jane Doe")
    assert (jane.contact_rank, jane.email, jane.source) == (1, "jane@acme.com", "job-posting")


async def test_re_research_keeps_a_primary_contact_the_user_chose(db_session):
    owner = await _owner(db_session, "keep@contacts.test")
    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )
    detail = await _detail(db_session, owner, company.id)
    cara = next(p for p in detail.people if p.name == "Cara Lead")
    await people_records_service.set_primary_contact(
        db_session,
        user_id=owner,
        company_id=company.id,
        person_id=cara.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(size="5,000 employees"),
        goal_id=await goal_id_for(db_session, owner),
    )

    detail = await _detail(db_session, owner, company.id)
    assert detail.primary_contact.name == "Cara Lead"


async def test_re_research_without_a_provider_keeps_the_enriched_email(db_session):
    owner = await _owner(db_session, "wipe@contacts.test")
    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )
    detail = await _detail(db_session, owner, company.id)
    ada = next(p for p in detail.people if p.name == "Ada Founder")
    await people_records_service.people_db.update_person(
        db_session,
        user_id=owner,
        person_id=ada.id,
        values={"email": "ada@acme.com", "source": "company-site+hunter"},
        goal_id=await goal_id_for(db_session, owner),
    )

    await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )

    detail = await _detail(db_session, owner, company.id)
    ada = next(p for p in detail.people if p.name == "Ada Founder")
    assert (ada.email, ada.source) == ("ada@acme.com", "company-site+hunter")
    assert detail.primary_contact.name == "Ada Founder"


async def test_only_the_first_pick_is_looked_up_with_the_users_key(db_session, monkeypatch):
    owner = await _owner(db_session, "enrich@contacts.test")
    looked_up: list[str] = []

    async def credentials(_db, *, user_id):
        return {"hunter": "user-key"}

    async def find_contact_info(_db, *, user_id, name, organization_name, domain):
        looked_up.append(name)
        return ContactMatch(
            email=f"{name.split()[0].lower()}@acme.com", linkedin_url=None
        ), "hunter"

    monkeypatch.setattr(contacts_service.enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(people_records_service, "find_contact_info", find_contact_info)

    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )

    assert looked_up == ["Ada Founder"]
    detail = await _detail(db_session, owner, company.id)
    assert detail.primary_contact.email == "ada@acme.com"


def _large_company_with_two_founders() -> CompanyDossier:
    founders = [
        Person(
            name="Piotr Founder",
            role_category=PersonRole.co_founder,
            title="Co-Founder & Research",
            source="company-site",
        ),
        Person(
            name="Mati Founder",
            role_category=PersonRole.co_founder,
            title="Co-Founder",
            source="company-site",
        ),
    ]
    return _dossier(size="5,000+ employees").model_copy(
        update={"people": PeopleResult(people=founders)}
    )


async def test_founders_at_a_large_company_are_saved_as_ways_in_not_as_the_contact(
    db_session, monkeypatch
):
    owner = await _owner(db_session, "wayin@contacts.test")

    async def credentials(_db, *, user_id):
        return {"hunter": "user-key"}

    async def find_contact_info(*_args, **_kwargs):
        raise AssertionError("a way in is not worth a credit")

    monkeypatch.setattr(contacts_service.enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(people_records_service, "find_contact_info", find_contact_info)

    company = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_large_company_with_two_founders(),
        goal_id=await goal_id_for(db_session, owner),
    )

    detail = await _detail(db_session, owner, company.id)
    ranked = sorted((p for p in detail.people if p.contact_rank), key=lambda p: p.contact_rank)
    assert [(p.name, p.contact_fallback) for p in ranked] == [
        ("Piotr Founder", True),
        ("Mati Founder", True),
    ]
    assert "A way in" in ranked[0].contact_reason
    assert detail.primary_contact is None


async def test_a_real_pick_later_replaces_the_ways_in(db_session):
    owner = await _owner(db_session, "replace@contacts.test")
    company = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_large_company_with_two_founders(),
        goal_id=await goal_id_for(db_session, owner),
    )
    recruiter = Person(
        name="Dan Talent",
        role_category=PersonRole.recruiter,
        title="Technical Recruiter",
        source="company-site",
    )
    founders = _large_company_with_two_founders().people.people

    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_large_company_with_two_founders().model_copy(
            update={"people": PeopleResult(people=[*founders, recruiter])}
        ),
        goal_id=await goal_id_for(db_session, owner),
    )

    detail = await _detail(db_session, owner, company.id)
    ranked = [p for p in detail.people if p.contact_rank]
    assert [(p.name, p.contact_fallback) for p in ranked] == [("Dan Talent", False)]
    assert detail.primary_contact.name == "Dan Talent"


async def test_no_lookup_without_a_connected_key(db_session, monkeypatch):
    owner = await _owner(db_session, "nokey@contacts.test")

    async def find_contact_info(*_args, **_kwargs):
        raise AssertionError("no key, no lookup")

    monkeypatch.setattr(people_records_service, "find_contact_info", find_contact_info)

    await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )


async def test_detail_lists_the_open_jobs_that_fit_the_person(db_session):
    owner = await _owner(db_session, "fit@contacts.test")
    postings = [
        RolePosting(
            title="Backend Engineer",
            url="https://boards.example/acme/1",
            location="Remote - Worldwide",
            workplace_type="remote",
        ),
        RolePosting(
            title="Backend Engineer",
            url="https://boards.example/acme/2",
            location="Berlin",
            country="DE",
            workplace_type="onsite",
        ),
        RolePosting(
            title="Account Executive",
            url="https://boards.example/acme/3",
            location="Remote - Worldwide",
            workplace_type="remote",
        ),
        RolePosting(
            title="Backend Engineer",
            url="https://boards.example/acme/4",
            location="Remote - Worldwide",
            workplace_type="remote",
            availability="not_seen_in_latest_scan",
        ),
    ]

    company = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(postings=postings),
        goal_id=await goal_id_for(db_session, owner),
    )

    detail = await _detail(db_session, owner, company.id)
    assert [role.url for role in detail.fitting_roles] == ["https://boards.example/acme/1"]
    assert detail.fitting_roles[0].reason
    assert detail.contact_search_title == "Founder"


async def test_hunter_domain_search_keeps_named_personal_addresses():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, params=dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "data": {
                    "emails": [
                        {
                            "value": "sam@acme.com",
                            "first_name": "Sam",
                            "last_name": "Hire",
                            "position": "Technical Recruiter",
                            "linkedin": None,
                        },
                        {"value": "x@acme.com", "first_name": None, "last_name": None},
                    ]
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        found = await hunter.domain_search(
            domain="acme.com", departments=("it", "hr"), api_key="k", client=client
        )

    assert seen["path"] == "/v2/domain-search"
    assert seen["params"]["department"] == "it,hr"
    assert seen["params"]["type"] == "personal"
    assert [(c.name, c.title, c.email) for c in found] == [
        ("Sam Hire", "Technical Recruiter", "sam@acme.com")
    ]


async def test_finding_more_people_adds_them_and_chooses_again(db_session, monkeypatch):
    owner = await _owner(db_session, "more@contacts.test")
    company = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(size="5,000 employees"),
        goal_id=await goal_id_for(db_session, owner),
    )

    async def credentials(_db, *, user_id):
        return {"hunter": "user-key"}

    async def domain_search(*, domain, departments, api_key, client):
        assert (domain, api_key) == ("acme.com", "user-key")
        assert "it" in departments and "hr" in departments
        return [FoundContact("Sam Hire", "Technical Recruiter", "sam@acme.com", None)]

    monkeypatch.setattr(contacts_service.enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(contacts_service.hunter, "domain_search", domain_search)

    await contacts_service.find_more_contacts(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    detail = await _detail(db_session, owner, company.id)
    sam = next(p for p in detail.people if p.name == "Sam Hire")
    assert (sam.contact_rank, sam.source, sam.email) == (1, "hunter", "sam@acme.com")


async def test_finding_more_people_needs_hunter(db_session):
    owner = await _owner(db_session, "nohunter@contacts.test")
    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )

    with pytest.raises(AppError) as error:
        await contacts_service.find_more_contacts(
            db_session,
            user_id=owner,
            company_id=company.id,
            goal_id=await goal_id_for(db_session, owner),
        )

    assert error.value.code == "hunter_not_connected"


def test_a_pasted_link_picks_for_the_fitting_job_closest_to_the_target_roles():
    profile = ProfileSnapshot(
        target_roles=["Backend Engineer"], work_preference=["remote"], location="Lahore, Pakistan"
    )
    remote = {"location": "Remote - Worldwide", "workplace_type": "remote"}
    postings = [
        RolePosting(title="Field Engineer", url="https://b/1", **remote),
        RolePosting(title="Senior Backend Engineer", url="https://b/2", **remote),
    ]

    assert contacts_service.target_role(None, profile, postings) == "Senior Backend Engineer"
    assert contacts_service.target_role("Data Analyst", profile, postings) == "Data Analyst"


def test_with_nothing_that_fits_the_closest_role_of_a_targeted_kind_is_used():
    """linear.app, 2026-11-05: "Analytics Engineer" was picked for a
    full-stack profile because it shares the word "engineer"."""
    profile = ProfileSnapshot(
        target_roles=["Software Engineer", "Full Stack Engineer"],
        work_preference=["remote"],
        location="Lahore, Pakistan",
    )
    north_america = {
        "location": "North America, Remote",
        "workplace_type": "remote",
        "country": "US",
    }
    postings = [
        RolePosting(title="Analytics Engineer", url="https://b/1", **north_america),
        RolePosting(title="Solutions Engineer, APAC", url="https://b/4", **north_america),
        RolePosting(title="Senior / Staff Fullstack Engineer", url="https://b/2", **north_america),
        RolePosting(title="Account Executive", url="https://b/3", **north_america),
    ]

    assert (
        contacts_service.target_role(None, profile, postings) == "Senior / Staff Fullstack Engineer"
    )
