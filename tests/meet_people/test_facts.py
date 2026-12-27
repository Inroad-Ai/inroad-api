"""Common ground, open to talk and the contact link: kept only when the facts
on both sides bear them out, saved, and returned."""

from __future__ import annotations

from collections import Counter

import pytest

from app.journeys.meet_people import service as meet_service
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.schemas.meet import Candidate, OpenToTalk
from app.pipelines.meet_people.schemas.sourcing import (
    SourcingPeopleSearch,
    SourcingPersonLinks,
    SourcingPersonSource,
)
from app.pipelines.meet_people.services import common_ground, people_search, scoring
from app.pipelines.meet_people.services.common_ground import ProfileFacts, School, Work
from tests.helpers import make_user
from tests.meet_people.fakes import meet_goal, person, search_body

pytestmark = pytest.mark.asyncio

ME = ProfileFacts(
    location="Karachi, Pakistan",
    skills=("Python", "air quality sensors"),
    work=(Work(title="Product Manager", company="Airlab"),),
    education=(School(institution="NED University"),),
)


def omar(**values) -> Candidate:
    quote = "Omar Ali builds air monitors in Karachi and studied at NED University."
    values.setdefault("title", "Product Manager")
    return Candidate(
        name="Omar Ali",
        place="Karachi",
        sources=[SourcingPersonSource(url="https://x.io/omar", kind="event", quote=quote)],
        **values,
    )


def pair(yours: str, theirs: str, kind: str = "same_problem", text: str = "") -> dict:
    return {"kind": kind, "yours": yours, "theirs": theirs, "text": text}


async def test_a_pair_is_kept_only_when_both_sides_have_the_words():
    kept = common_ground.checked(
        [
            pair("air quality sensors", "air monitors", text="You both work on air."),
            pair("Rust compilers", "air monitors"),
            pair("Python", "quantum chemistry"),
            pair("Python", "air monitors", kind="same_blood_type"),
        ],
        omar(),
        ME,
    )

    assert [(c.yours, c.theirs) for c in kept] == [("air quality sensors", "air monitors")]


async def test_a_shared_job_title_alone_is_not_common_ground():
    given = [pair("Product Manager", "Product Manager", kind="same_work")]

    assert common_ground.checked(given, omar(), ME) == []
    assert common_ground.from_code(omar(), ProfileFacts(work=ME.work), None) == []


async def test_a_sentence_with_new_facts_is_replaced_by_codes_own():
    given = [pair("NED University", "NED University", "same_school", "You both left in 2019.")]

    [kept] = common_ground.checked(given, omar(), ME)

    assert "2019" not in kept.text and "NED University" in kept.text


async def test_code_finds_only_what_it_can_prove():
    found = common_ground.from_code(omar(), ME, None)

    assert [c.kind for c in found] == ["same_place", "same_school"]
    assert common_ground.from_code(omar(), ProfileFacts(), None) == []


async def test_the_profile_block_has_no_email_or_phone():
    from app.models.profile import Profile

    profile = Profile(
        first_name="Nadia",
        last_name="Khan",
        email="nadia@example.com",
        phone="+92 300 1234567",
        location="Karachi",
        resume_parsed_json={
            "summary": "Sensors since 2019 - 2021. Mail nadia@example.com or +92 300 1234567."
        },
    )

    block = common_ground.profile_facts(profile).lines()

    assert "2019 - 2021" in block
    assert "example.com" not in block and "1234567" not in block and "Nadia" not in block


async def test_open_to_talk_is_an_exact_quote_or_nothing():
    said = omar(
        context="Bio: I build sensors. Happy to chat about air quality.",
        links=SourcingPersonLinks(github="https://github.com/omar"),
    )

    found = common_ground.open_to_talk(said)

    assert found == OpenToTalk(
        quote="Happy to chat about air quality.", source_url="https://github.com/omar"
    )
    assert common_ground.open_to_talk(omar()) is None


async def test_sourcings_contact_link_and_quote_are_taken():
    found = person("Sara Malik") | {
        "links": {"contact": "https://x.io/contact"},
        "open_to_talk": {"quote": "Say hello any time.", "url": "https://x.io/sara"},
    }
    bad = person("Hina Raza") | {"links": {"contact": "javascript:alert(1)"}}
    search = SourcingPeopleSearch.model_validate(search_body("r:0", people=[found, bad]))

    sara, hina = people_search.candidates(search)

    assert sara.links.contact == "https://x.io/contact"
    assert sara.open_to_talk.source_url == "https://x.io/sara"
    assert hina.links.contact is None and hina.open_to_talk is None


class SharedModel:
    async def generate_structured(self, prompt: str, schema):
        assert "THE USER (their confirmed profile):" in prompt and "NED University" in prompt
        check = {"result": "match", "evidence": "air monitors"}
        return schema.model_validate(
            {
                "people": [
                    {
                        "n": 1,
                        "role": {"result": "match", "evidence": "Product Manager"},
                        "place": check,
                        "why": "Builds air monitors.",
                        "common_ground": [pair("air quality sensors", "air monitors")],
                    }
                ]
            }
        )


async def test_scoring_saves_and_returns_what_is_shared(db_session):
    user_id = await make_user(db_session, "facts@example.com")
    goal = await meet_goal(db_session, user_id)
    person_in = omar(
        links=SourcingPersonLinks(contact="https://x.io/contact"),
        open_to_talk=OpenToTalk(quote="Say hello.", source_url="https://x.io/omar"),
    )
    [scored] = await scoring.score(
        SharedModel(), MeetPeopleIntent(who="Product managers"), [person_in], None,
        Counter(), [], me=ME,
    )  # fmt: skip
    await meet_db.save_found(db_session, user_id=user_id, goal_id=goal.id, people=[scored])
    await db_session.commit()

    shown = await meet_service.get_goal_people(db_session, user_id=user_id, goal_id=goal.id)
    [saved] = shown.earlier[0].people

    assert [c.yours for c in saved.common_ground] == ["air quality sensors"]
    assert saved.open_to_talk.quote == "Say hello."
    assert saved.contact_url == "https://x.io/contact"
    assert saved.conversation == "none" and saved.meeting is None and not saved.has_draft
