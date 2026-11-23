from __future__ import annotations

from app.schemas.career_arc import CareerArcExtraction
from app.services.career_arc_merge import merge_extractions
from tests.career_arc_builders import content, role_content


def _merge(*sections: CareerArcExtraction) -> CareerArcExtraction:
    return merge_extractions(list(sections))


def test_one_section_comes_back_unchanged():
    section = CareerArcExtraction(roles=[role_content("Payly", content("A"), content("B"))])

    merged = _merge(section)

    assert [story.title for story in merged.roles[0].stories] == ["A", "B"]


def test_a_section_that_names_no_role_continues_the_last_one():
    first = CareerArcExtraction(roles=[role_content("Digital Upgraders", content("Story one"))])
    second = CareerArcExtraction(roles=[role_content(None, content("Story two"))])

    merged = _merge(first, second)

    assert len(merged.roles) == 1
    assert [story.title for story in merged.roles[0].stories] == ["Story one", "Story two"]


def test_a_role_named_again_later_absorbs_the_new_stories():
    first = CareerArcExtraction(
        roles=[role_content("Payly", content("A")), role_content("Nova", content("B"))]
    )
    second = CareerArcExtraction(roles=[role_content("payly", content("C"))])

    merged = _merge(first, second)

    assert [r.organization for r in merged.roles] == ["Payly", "Nova"]
    assert [s.title for s in merged.roles[0].stories] == ["A", "C"]


def test_two_roles_at_one_company_stay_separate_when_titles_differ():
    first = CareerArcExtraction(roles=[role_content("Payly", content("A"), role="Engineer")])
    second = CareerArcExtraction(roles=[role_content("Payly", content("B"), role="Staff Engineer")])

    assert len(_merge(first, second).roles) == 2


def test_the_same_story_seen_in_overlapping_sections_is_kept_once_and_the_fuller_copy_wins():
    first = CareerArcExtraction(
        roles=[role_content("Payly", content("Story 3: Feed speed-up", situation="Slow."))]
    )
    second = CareerArcExtraction(
        roles=[
            role_content(
                "Payly",
                content(
                    "Feed speed-up",
                    situation="The feed took 3 s to load.",
                    outcome="Down to 700 ms.",
                    skills=["Postgres"],
                ),
            )
        ]
    )

    stories = _merge(first, second).roles[0].stories

    assert len(stories) == 1
    assert stories[0].situation == "The feed took 3 s to load."
    assert stories[0].outcome == "Down to 700 ms."
    assert stories[0].skills == ["Postgres"]


def test_a_continuation_with_no_earlier_role_still_keeps_its_stories():
    merged = _merge(CareerArcExtraction(roles=[role_content(None, content("Orphan"))]))

    assert merged.roles[0].organization is None
    assert merged.roles[0].stories[0].title == "Orphan"


def test_missing_role_details_are_filled_from_a_later_mention():
    first = CareerArcExtraction(roles=[role_content("Payly", content("A"))])
    second = CareerArcExtraction(
        roles=[role_content("Payly", content("B"), role="Backend Engineer", start_date="2022")]
    )

    role = _merge(first, second).roles[0]

    assert role.role == "Backend Engineer"
    assert role.start_date == "2022"


def test_lists_are_joined_without_duplicates_ignoring_case():
    first = CareerArcExtraction(themes=["Measure first"], skills=["Python", "Kafka"])
    second = CareerArcExtraction(
        themes=["measure first", "Fail on purpose"], skills=["kafka", "Redis"]
    )

    merged = _merge(first, second)

    assert merged.themes == ["Measure first", "Fail on purpose"]
    assert merged.skills == ["Python", "Kafka", "Redis"]


def test_the_first_summary_and_looking_for_win():
    merged = _merge(
        CareerArcExtraction(story=None, looking_for="A small remote team"),
        CareerArcExtraction(story="Backend engineer.", looking_for="Something else"),
        CareerArcExtraction(story="Later summary"),
    )

    assert merged.story == "Backend engineer."
    assert merged.looking_for == "A small remote team"


def test_nothing_in_gives_nothing_out():
    merged = _merge(CareerArcExtraction())

    assert merged.roles == []
    assert merged.story is None


def test_the_inputs_are_not_changed():
    first = CareerArcExtraction(roles=[role_content("Payly", content("A"))])
    second = CareerArcExtraction(roles=[role_content("Payly", content("B"))])

    _merge(first, second)

    assert [s.title for s in first.roles[0].stories] == ["A"]
