"""The Overview's insights, on the real test database."""

from __future__ import annotations

from app.schemas.dossier import (
    CompanyDossier,
    HiringResult,
    PeopleResult,
    Person,
    PersonRole,
    RolePosting,
)
from app.services import companies as companies_service
from app.services import overview_insights
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner

REMOTE = {"location": "Remote - Worldwide", "workplace_type": "remote"}


def _dossier(domain: str, postings, people=()) -> CompanyDossier:
    return CompanyDossier(
        domain=domain,
        hiring=HiringResult(is_hiring=True, role_postings=postings),
        people=PeopleResult(people=list(people)),
    )


async def test_companies_with_a_fitting_role_come_first_with_one_next_step(db_session):
    owner = await _owner(db_session, "next@steps.test")
    founder = Person(
        name="Ada Founder", role_category=PersonRole.founder, title="Founder & CEO", source="s"
    )
    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(
            "nofit.com", [RolePosting(title="Account Executive", url="https://n/1", **REMOTE)]
        ),
        goal_id=await goal_id_for(db_session, owner),
    )
    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(
            "fit.com",
            [RolePosting(title="Backend Engineer", url="https://f/1", **REMOTE)],
            people=[founder],
        ),
        goal_id=await goal_id_for(db_session, owner),
    )

    found = await overview_insights.overview(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )
    first, second = found.next_steps

    assert (first.domain, first.role_title, first.fitting_roles) == (
        "fit.com",
        "Backend Engineer",
        1,
    )
    assert first.contact is not None and first.contact.name == "Ada Founder"
    assert first.action == "Write to Ada Founder"
    assert second.domain == "nofit.com" and second.fitting_roles == 0
    assert second.action.startswith("Find")
    assert (found.companies_considered, found.companies_with_fit, found.fitting_roles) == (2, 1, 1)
    assert (found.contacts_ready, found.contacts_with_email) == (1, 0)


async def test_no_companies_means_an_empty_overview(db_session):
    owner = await _owner(db_session, "empty@steps.test")

    found = await overview_insights.overview(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    assert found.next_steps == [] and found.skills == [] and found.hiring == []


async def test_skills_in_demand_count_the_fitting_roles_and_mark_what_the_person_has(
    db_session,
):
    owner = await _owner(db_session, "skills@steps.test", skills=("python",))
    postings = [
        RolePosting(
            title="Backend Engineer", url="https://s/1", skills=["Python", "Kafka"], **REMOTE
        ),
        RolePosting(
            title="Backend Engineer II", url="https://s/2", skills=["Kafka", "Go"], **REMOTE
        ),
    ]
    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier("skills.com", postings),
        goal_id=await goal_id_for(db_session, owner),
    )

    found = await overview_insights.overview(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    assert [(s.skill, s.roles, s.have) for s in found.skills] == [
        ("Kafka", 2, False),
        ("Go", 1, False),
        ("Python", 1, True),
    ]
