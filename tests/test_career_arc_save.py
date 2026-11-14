"""Reading and saving the stored career arc, against the real test database
(each test in a rolled-back transaction), plus the shape rules that guard it."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from app.core.career_arc_limits import (
    INTRO_MAX,
    LINK_MAX,
    LONG_FIELD_MAX,
    MAX_LINKS,
    MAX_ROLES,
    MAX_STORIES_PER_ROLE,
    MAX_STORIES_TOTAL,
    MAX_STORY_SKILLS,
    OVERVIEW_MAX,
    TITLE_MAX,
)
from app.core.errors import AppError
from app.schemas.career_arc import CareerArcDocument, CareerArcRole
from app.schemas.profile import ProfileUpsert
from app.services import career_arc as career_arc_service
from app.services import profile as profile_service
from tests.career_arc_builders import document, role, story
from tests.helpers import make_user


async def _user_with_profile(db_session, email: str) -> uuid.UUID:
    user_id = await make_user(db_session, email)
    await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=ProfileUpsert(
            first_name="Ada", last_name="Lovelace", email=email, phone="+1 555 0100"
        ),
    )
    return user_id


async def test_reading_before_a_profile_exists_is_a_404(db_session):
    user_id = await make_user(db_session, "noprofile-arc@example.com")

    with pytest.raises(AppError) as exc_info:
        await career_arc_service.get_career_arc(db_session, user_id=user_id)

    assert exc_info.value.code == "profile_not_found"


async def test_saving_before_a_profile_exists_is_a_404_and_creates_nothing(db_session):
    user_id = await make_user(db_session, "noprofile-save@example.com")

    with pytest.raises(AppError) as exc_info:
        await career_arc_service.save_career_arc(
            db_session, user_id=user_id, document=document(role("Payly", story()))
        )

    assert exc_info.value.code == "profile_not_found"
    with pytest.raises(AppError):
        await profile_service.get_profile(db_session, user_id=user_id)


async def test_a_profile_without_an_arc_reads_as_none(db_session):
    user_id = await _user_with_profile(db_session, "empty-arc@example.com")

    assert await career_arc_service.get_career_arc(db_session, user_id=user_id) is None


async def test_save_then_get_round_trips_the_whole_arc(db_session):
    user_id = await _user_with_profile(db_session, "roundtrip@example.com")
    arc = document(
        role(
            "Payly",
            story(
                "Queue", outcome="Fewer lost orders", limits="One quarter of data", featured=True
            ),
            story("Billing", skills=["Postgres"]),
            role="Backend Engineer",
            kind="job",
            overview="A payments company",
            stack=["Python", "Kafka"],
        ),
        role("Moodly", kind="project"),
        story="Backend engineer.",
        looking_for="A small remote team",
        themes=["Measure first"],
        principles=["A number without a method is a guess"],
        skills=["Python", "Postgres"],
    )

    saved = await career_arc_service.save_career_arc(db_session, user_id=user_id, document=arc)
    fetched = await career_arc_service.get_career_arc(db_session, user_id=user_id)

    assert saved == arc
    assert fetched == arc


async def test_a_save_replaces_the_whole_document(db_session):
    user_id = await _user_with_profile(db_session, "replace@example.com")
    keep = role("Nova", story("Kept"))
    await career_arc_service.save_career_arc(
        db_session, user_id=user_id, document=document(role("Payly", story("Old")), keep)
    )

    await career_arc_service.save_career_arc(db_session, user_id=user_id, document=document(keep))

    fetched = await career_arc_service.get_career_arc(db_session, user_id=user_id)
    assert [r.organization for r in fetched.roles] == ["Nova"]


async def test_saving_an_empty_arc_is_allowed(db_session):
    user_id = await _user_with_profile(db_session, "emptysave@example.com")

    saved = await career_arc_service.save_career_arc(
        db_session, user_id=user_id, document=document()
    )

    assert saved.roles == []


async def test_a_large_arc_saves_and_reads_back(db_session):
    user_id = await _user_with_profile(db_session, "large-arc@example.com")
    roles = [
        role(f"Org {r}", *[story(f"Story {r}-{i}", actions="a" * 3000) for i in range(20)])
        for r in range(15)
    ]

    saved = await career_arc_service.save_career_arc(
        db_session, user_id=user_id, document=document(*roles)
    )
    fetched = await career_arc_service.get_career_arc(db_session, user_id=user_id)

    assert saved.story_count == 300
    assert fetched == saved


async def test_one_users_save_never_touches_another_users_arc(db_session):
    ada = await _user_with_profile(db_session, "ada-iso@example.com")
    grace = await _user_with_profile(db_session, "grace-iso@example.com")
    await career_arc_service.save_career_arc(
        db_session, user_id=ada, document=document(role("Ada Co", story("Ada story")))
    )

    assert await career_arc_service.get_career_arc(db_session, user_id=grace) is None
    await career_arc_service.save_career_arc(
        db_session, user_id=grace, document=document(role("Grace Co", story("Grace story")))
    )

    ada_arc = await career_arc_service.get_career_arc(db_session, user_id=ada)
    assert [r.organization for r in ada_arc.roles] == ["Ada Co"]


async def test_a_save_leaves_the_resume_data_alone(db_session):
    user_id = await _user_with_profile(db_session, "resume-safe@example.com")
    await profile_service.save_profile(
        db_session,
        user_id=user_id,
        data=ProfileUpsert(
            first_name="Ada",
            last_name="Lovelace",
            email="resume-safe@example.com",
            phone="+1 555 0100",
            skills=["Python"],
        ),
    )

    await career_arc_service.save_career_arc(
        db_session, user_id=user_id, document=document(role("Payly", story()))
    )

    profile = await profile_service.get_profile(db_session, user_id=user_id)
    assert profile.resume_parsed_json == {"skills": ["Python"]}


async def test_the_stored_value_is_plain_json_with_a_schema_version(db_session):
    user_id = await _user_with_profile(db_session, "stored-json@example.com")
    item = story("Stored")
    owner = role("Payly", item)

    await career_arc_service.save_career_arc(db_session, user_id=user_id, document=document(owner))

    raw = (
        await db_session.execute(
            text("SELECT career_arc_parsed_json FROM profiles WHERE user_id = :id"),
            {"id": user_id},
        )
    ).scalar_one()
    assert raw["schema_version"] == 1
    assert raw["roles"][0]["id"] == str(owner.id)
    assert raw["roles"][0]["stories"][0]["id"] == str(item.id)
    assert raw["roles"][0]["stories"][0]["title"] == "Stored"


def test_only_a_title_is_required_for_a_story_and_nothing_for_a_role():
    assert story().situation is None
    assert story().use_in_outreach is True
    assert role(None).stories == []


def test_a_blank_story_title_is_refused():
    with pytest.raises(ValidationError):
        story("")


@pytest.mark.parametrize(
    "fields",
    [
        {"title": "t" * (TITLE_MAX + 1)},
        {"why": "w" * (LONG_FIELD_MAX + 1)},
        {"limits": "l" * (LONG_FIELD_MAX + 1)},
        {"skills": [f"s{i}" for i in range(MAX_STORY_SKILLS + 1)]},
        {"skills": ["s" * 61]},
        {"links": [f"https://e.com/{i}" for i in range(MAX_LINKS + 1)]},
        {"links": ["https://e.com/" + "x" * LINK_MAX]},
        {"source": "guessed"},
    ],
)
def test_a_story_over_a_limit_is_refused(fields):
    with pytest.raises(ValidationError):
        story(**fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"organization": "o" * 201},
        {"overview": "o" * (OVERVIEW_MAX + 1)},
        {"stack": [f"t{i}" for i in range(41)]},
        {"kind": "hobby"},
    ],
)
def test_a_role_over_a_limit_is_refused(fields):
    with pytest.raises(ValidationError):
        CareerArcRole(id=uuid.uuid4(), **fields)


def test_a_story_exactly_at_a_limit_is_accepted():
    item = story(title="t" * TITLE_MAX, why="w" * LONG_FIELD_MAX, skills=["s"] * MAX_STORY_SKILLS)

    assert len(item.title) == TITLE_MAX


def test_more_than_the_role_cap_is_refused():
    with pytest.raises(ValidationError):
        document(*[role(f"Org {i}") for i in range(MAX_ROLES + 1)])


def test_more_than_the_stories_per_role_cap_is_refused():
    with pytest.raises(ValidationError):
        role("Payly", *[story(f"S{i}") for i in range(MAX_STORIES_PER_ROLE + 1)])


def test_more_than_the_total_story_cap_is_refused():
    per_role = MAX_STORIES_PER_ROLE
    roles = [
        role(f"Org {r}", *[story(f"S{r}-{i}") for i in range(per_role)])
        for r in range(MAX_STORIES_TOTAL // per_role + 1)
    ]

    with pytest.raises(ValidationError):
        document(*roles)


def test_duplicate_ids_are_refused_across_roles_and_stories():
    item = story()

    with pytest.raises(ValidationError):
        document(role("A", item), role("B", item))


def test_a_role_and_a_story_may_not_share_an_id():
    item = story()
    clash = CareerArcRole(id=item.id, organization="B")

    with pytest.raises(ValidationError):
        document(role("A", item), clash)


def test_an_intro_over_the_limit_is_refused():
    with pytest.raises(ValidationError):
        CareerArcDocument(story="s" * (INTRO_MAX + 1))


@pytest.mark.parametrize("field", ["themes", "principles", "skills"])
def test_a_list_with_an_over_long_item_is_refused(field):
    with pytest.raises(ValidationError):
        CareerArcDocument(**{field: ["x" * 501]})
