"""Tests for the profile service and its db layer, against the real Postgres
test database (see conftest.py's db_session fixture), each test in its own
rolled-back transaction. Same reasoning as test_auth.py: this stack talks to
Postgres directly through SQLAlchemy, so there's no HTTP boundary to mock.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.errors import AppError
from app.db import profiles as profiles_db
from app.models.user import User
from app.schemas.career_arc import CareerArcDocument
from app.schemas.profile import ProfileOut, ProfileUpsert, WorkPreferenceOption
from app.schemas.resume import (
    CertificateEntry,
    EducationEntry,
    LanguageEntry,
    ProjectEntry,
    WorkHistoryEntry,
)
from app.services import auth as auth_service
from app.services import profile as profile_service
from tests.career_arc_builders import document, role, story
from tests.helpers import make_user


def _submission(**overrides) -> ProfileUpsert:
    fields = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "phone": "+1 555 0100",
        "work_preference": [WorkPreferenceOption.remote, WorkPreferenceOption.hybrid],
        "target_roles": ["Backend Engineer", "Platform Engineer"],
    }
    fields.update(overrides)
    return ProfileUpsert(**fields)


async def test_get_profile_before_one_exists(db_session):
    user_id = await make_user(db_session, "noprofile@example.com")

    with pytest.raises(AppError) as exc_info:
        await profile_service.get_profile(db_session, user_id=user_id)

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "profile_not_found"


async def test_save_then_get_profile(db_session):
    user_id = await make_user(db_session, "saver@example.com")

    saved = await profile_service.save_profile(db_session, user_id=user_id, data=_submission())
    assert saved.user_id == user_id
    assert saved.work_preference == ["remote", "hybrid"]
    assert saved.target_roles == ["Backend Engineer", "Platform Engineer"]
    # Parsed resume and career-arc data is written by the parsing flow, not
    # by a profile save, so it stays null through an upsert.
    assert saved.resume_parsed_json is None
    assert saved.career_arc_parsed_json is None

    fetched = await profile_service.get_profile(db_session, user_id=user_id)
    assert fetched.id == saved.id
    assert fetched.first_name == "Ada"


async def test_save_profile_twice_updates_in_place(db_session):
    user_id = await make_user(db_session, "editor@example.com")

    first = await profile_service.save_profile(db_session, user_id=user_id, data=_submission())
    second = await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=_submission(first_name="Grace", target_roles=["Compiler Engineer"]),
    )

    assert second.id == first.id
    assert second.first_name == "Grace"
    assert second.target_roles == ["Compiler Engineer"]


async def test_profile_reads_are_scoped_to_the_owner(db_session):
    owner = await make_user(db_session, "owner@example.com")
    other = await make_user(db_session, "other@example.com")

    await profile_service.save_profile(db_session, user_id=owner, data=_submission())

    assert await profiles_db.get_profile_by_user_id(db_session, user_id=other) is None


async def test_profile_writes_cannot_cross_users(db_session):
    owner = await make_user(db_session, "owner2@example.com")
    other = await make_user(db_session, "other2@example.com")

    await profile_service.save_profile(db_session, user_id=owner, data=_submission())
    await profile_service.save_profile(
        db_session, user_id=other, data=_submission(first_name="Someone")
    )

    owner_profile = await profile_service.get_profile(db_session, user_id=owner)
    assert owner_profile.first_name == "Ada"


async def test_save_persists_the_confirmed_parse(db_session):
    """The write half of the resume flow: the parse route returns a result,
    the user edits it, and it lands here like any other profile change."""
    user_id = await make_user(db_session, "parsed@example.com")

    saved = await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=_submission(
            location="Berlin, Germany",
            linkedin_url="https://linkedin.com/in/ada",
            github_url="https://github.com/ada",
            portfolio_url="https://ada.dev",
            x_url="https://x.com/ada",
            skills=["Python", "PostgreSQL"],
            work_history=[WorkHistoryEntry(company="Acme", title="Backend Engineer")],
            education=[
                EducationEntry(
                    institution="Cambridge",
                    degree="BSc",
                    start_date="Sep 1832",
                    end_date="Jun 1835",
                )
            ],
            certificates=[
                CertificateEntry(
                    name="Analytical Engine Design",
                    issuer="Royal Society",
                    date="1843",
                    credential_id="AE-1843",
                )
            ],
            languages=[LanguageEntry(language="English", proficiency="native")],
        ),
    )

    assert saved.location == "Berlin, Germany"
    assert saved.github_url == "https://github.com/ada"
    assert saved.x_url == "https://x.com/ada"
    assert saved.resume_parsed_json["skills"] == ["Python", "PostgreSQL"]
    assert saved.resume_parsed_json["work_history"][0]["company"] == "Acme"
    assert saved.resume_parsed_json["education"][0]["institution"] == "Cambridge"
    assert saved.resume_parsed_json["education"][0]["start_date"] == "Sep 1832"
    assert saved.resume_parsed_json["certificates"][0]["credential_id"] == "AE-1843"
    assert saved.resume_parsed_json["languages"][0]["proficiency"] == "native"

    out = ProfileOut.from_profile(await profile_service.get_profile(db_session, user_id=user_id))
    assert out.skills == ["Python", "PostgreSQL"]
    assert out.work_history[0].title == "Backend Engineer"
    assert out.education[0].degree == "BSc"
    assert out.education[0].end_date == "Jun 1835"
    assert out.certificates[0].issuer == "Royal Society"
    assert out.languages[0].language == "English"


async def test_save_persists_projects_and_summary(db_session):
    user_id = await make_user(db_session, "projects@example.com")

    saved = await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=_submission(
            summary="Backend engineer, nine years on data pipelines.",
            projects=[
                ProjectEntry(
                    name="Notation",
                    description="A parser for mechanical notation.",
                    url="https://github.com/ada/notation",
                    live_url="https://notation.example.com",
                    company="Analytical Engines",
                )
            ],
        ),
    )

    assert saved.resume_parsed_json["summary"].startswith("Backend engineer")
    assert saved.resume_parsed_json["projects"][0]["name"] == "Notation"

    out = ProfileOut.from_profile(await profile_service.get_profile(db_session, user_id=user_id))
    assert out.summary == "Backend engineer, nine years on data pipelines."
    assert out.projects[0].url == "https://github.com/ada/notation"
    assert out.projects[0].live_url == "https://notation.example.com"
    assert out.projects[0].company == "Analytical Engines"


async def test_a_profile_with_no_projects_or_summary_reads_back_empty(db_session):
    """An older parse, written before these fields existed, has neither key in
    its stored JSON. Reading it must not blow up."""
    user_id = await make_user(db_session, "legacy@example.com")
    await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(skills=["Python"])
    )
    profile = await profile_service.get_profile(db_session, user_id=user_id)
    profile.resume_parsed_json = {"skills": ["Python"]}

    out = ProfileOut.from_profile(profile)

    assert out.summary is None
    assert out.projects == []
    assert out.skills == ["Python"]


async def test_a_save_without_resume_fields_leaves_an_existing_parse_alone(db_session):
    """The one that matters: the settings form doesn't carry resume data, and
    saving it must not blank out a parse the user already confirmed."""
    user_id = await make_user(db_session, "keeper@example.com")
    await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(skills=["Python"])
    )

    saved = await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(first_name="Grace")
    )

    assert saved.first_name == "Grace"
    assert saved.resume_parsed_json["skills"] == ["Python"]


async def test_a_partial_resume_update_preserves_omitted_sections(db_session):
    user_id = await make_user(db_session, "partial-parse@example.com")
    await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=_submission(
            skills=["Python"],
            certificates=[CertificateEntry(name="Cloud Architect")],
            languages=[LanguageEntry(language="English", proficiency="fluent")],
        ),
    )

    saved = await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=_submission(skills=["Python", "Rust"]),
    )

    assert saved.resume_parsed_json["skills"] == ["Python", "Rust"]
    assert saved.resume_parsed_json["certificates"][0]["name"] == "Cloud Architect"
    assert saved.resume_parsed_json["languages"][0]["language"] == "English"


async def test_concurrent_partial_resume_updates_preserve_both_sections(test_database_url):
    engine = create_async_engine(test_database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    email = f"concurrent-profile-{uuid.uuid4()}@example.com"

    try:
        async with sessions() as setup_session:
            user_id = await make_user(setup_session, email)
            await profile_service.save_profile(
                setup_session,
                user_id=user_id,
                data=_submission(),
            )

        async def save_partial(data: ProfileUpsert) -> None:
            async with sessions() as session:
                await profile_service.save_profile(session, user_id=user_id, data=data)

        await asyncio.gather(
            save_partial(_submission(skills=["Python", "Rust"])),
            save_partial(
                _submission(
                    certificates=[CertificateEntry(name="Distributed Systems")],
                )
            ),
        )

        async with sessions() as verify_session:
            saved = await profile_service.get_profile(verify_session, user_id=user_id)
            assert saved.resume_parsed_json["skills"] == ["Python", "Rust"]
            assert saved.resume_parsed_json["certificates"][0]["name"] == "Distributed Systems"
    finally:
        async with sessions() as cleanup_session:
            await cleanup_session.execute(delete(User).where(User.email == email))
            await cleanup_session.commit()
        await engine.dispose()


async def test_an_empty_list_clears_the_parse(db_session):
    user_id = await make_user(db_session, "clearer@example.com")
    await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(skills=["Python"])
    )

    saved = await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(skills=[])
    )

    assert saved.resume_parsed_json["skills"] == []


async def test_parsed_resume_writes_cannot_cross_users(db_session):
    owner = await make_user(db_session, "owner3@example.com")
    other = await make_user(db_session, "other3@example.com")

    await profile_service.save_profile(
        db_session, user_id=owner, data=_submission(skills=["Python"], location="Berlin")
    )
    await profile_service.save_profile(
        db_session, user_id=other, data=_submission(skills=["Rust"], location="Lisbon")
    )

    owner_profile = await profile_service.get_profile(db_session, user_id=owner)
    assert owner_profile.resume_parsed_json["skills"] == ["Python"]
    assert owner_profile.location == "Berlin"


async def test_get_user_returns_id_and_email(db_session):
    user_id = await make_user(db_session, "me@example.com")

    user = await auth_service.get_user(db_session, user_id=user_id)

    assert user.id == user_id
    assert user.email == "me@example.com"


async def test_get_user_rejects_an_unknown_id(db_session):
    with pytest.raises(AppError) as exc_info:
        await auth_service.get_user(db_session, user_id=uuid.uuid4())

    assert exc_info.value.status_code == 401


async def test_relocation_regions_are_saved_once_each_and_only_from_the_list(db_session):
    user_id = await make_user(db_session, "regions@profile.test")
    saved = await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=_submission(work_preference=["relocation"], regions=["canada", "uk", "canada"]),
    )
    assert ProfileOut.from_profile(saved).regions == ["canada", "uk"]

    with pytest.raises(ValueError):
        _submission(regions=["mars"])


async def test_excluded_places_are_saved_normalized_and_kept_when_omitted(db_session):
    user_id = await make_user(db_session, "excluded@profile.test")
    saved = await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=_submission(excluded_places=["in", " IN", "Asia_Pacific"]),
    )
    assert ProfileOut.from_profile(saved).excluded_places == ["IN", "asia_pacific"]

    # A form that does not carry the list leaves it alone.
    saved = await profile_service.save_profile(db_session, user_id=user_id, data=_submission())
    assert saved.excluded_places == ["IN", "asia_pacific"]

    saved = await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(excluded_places=[])
    )
    assert saved.excluded_places == []


@pytest.mark.parametrize("place", ["I1", "mars", "India"])
def test_excluded_places_must_be_a_country_code_or_a_listed_region(place):
    with pytest.raises(ValueError):
        _submission(excluded_places=[place])


def _arc(title: str = "Checkout queue") -> CareerArcDocument:
    return document(role("Payly", story(title)))


async def test_a_profile_save_can_carry_a_career_arc(db_session):
    user_id = await make_user(db_session, "arc-carry@example.com")
    arc = _arc()

    saved = await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(career_arc=arc)
    )

    assert saved.career_arc_parsed_json["roles"][0]["stories"][0]["title"] == "Checkout queue"
    assert ProfileOut.from_profile(saved).career_arc == arc


async def test_a_profile_save_without_a_career_arc_leaves_the_saved_one_alone(db_session):
    user_id = await make_user(db_session, "arc-omit@example.com")
    arc = _arc()
    await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(career_arc=arc)
    )

    saved = await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(first_name="Grace")
    )

    assert saved.first_name == "Grace"
    assert ProfileOut.from_profile(saved).career_arc == arc


async def test_sending_a_null_career_arc_clears_it_to_sql_null(db_session):
    user_id = await make_user(db_session, "arc-null@example.com")
    await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(career_arc=_arc())
    )

    saved = await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(career_arc=None)
    )

    assert saved.career_arc_parsed_json is None
    assert ProfileOut.from_profile(saved).career_arc is None
    stored = await db_session.execute(
        text("SELECT career_arc_parsed_json IS NULL FROM profiles WHERE user_id = :id"),
        {"id": user_id},
    )
    assert stored.scalar_one() is True


async def test_a_new_career_arc_replaces_the_old_one_instead_of_merging(db_session):
    user_id = await make_user(db_session, "arc-replace@example.com")
    await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(career_arc=_arc("Old"))
    )

    saved = await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(career_arc=_arc("New"))
    )

    titles = [s["title"] for r in saved.career_arc_parsed_json["roles"] for s in r["stories"]]
    assert titles == ["New"]


async def test_saving_a_career_arc_does_not_disturb_the_resume_data(db_session):
    user_id = await make_user(db_session, "arc-resume@example.com")
    await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(skills=["Python"])
    )

    saved = await profile_service.save_profile(
        db_session, user_id=user_id, data=_submission(career_arc=_arc())
    )

    assert saved.resume_parsed_json == {"skills": ["Python"]}


def test_a_profile_with_no_career_arc_reads_back_as_none():
    assert ProfileUpsert.model_validate(_submission().model_dump()).career_arc is None


def test_anywhere_replaces_the_other_regions_on_save():
    body = _submission(regions=["uk", "worldwide", "us"])

    assert [r.value for r in body.regions] == ["worldwide"]
    assert [r.value for r in _submission(regions=["uk", "us", "uk"]).regions] == ["uk", "us"]
