from __future__ import annotations

from app.core.career_arc_limits import (
    LONG_FIELD_MAX,
    MAX_ROLES,
    MAX_STORIES_PER_ROLE,
    MAX_STORIES_TOTAL,
    MAX_STORY_SKILLS,
    OVERVIEW_MAX,
)
from app.schemas.career_arc import CareerArcExtraction
from app.services.career_arc_build import build_document, stories_of
from tests.career_arc_builders import content, role_content


def _build(*roles, **fields):
    return build_document(CareerArcExtraction(roles=list(roles), **fields))


def test_every_role_and_story_gets_its_own_id_and_the_uploaded_source():
    document, warnings = _build(
        role_content("Payly", content("A"), content("B")), role_content("Nova", content("C"))
    )

    ids = [role.id for role in document.roles] + [s.id for s in stories_of(document)]
    assert len(set(ids)) == 5
    assert {s.source for s in stories_of(document)} == {"uploaded"}
    assert all(s.use_in_outreach and not s.featured for s in stories_of(document))
    assert warnings == []


def test_stories_stay_under_the_role_they_belong_to_in_order():
    document, _ = _build(role_content("Payly", content("A"), content("B")))

    assert [s.title for s in document.roles[0].stories] == ["A", "B"]


def test_a_field_over_its_limit_is_trimmed_with_a_warning_that_names_the_story():
    document, warnings = _build(role_content("Payly", content("A", why="w" * (LONG_FIELD_MAX + 5))))

    story = document.roles[0].stories[0]
    assert len(story.why) == LONG_FIELD_MAX
    assert [(w.item_id, w.field, w.reason) for w in warnings] == [(story.id, "why", "trimmed")]


def test_a_long_role_overview_is_trimmed_with_a_warning():
    document, warnings = _build(role_content("Payly", overview="o" * (OVERVIEW_MAX + 1)))

    assert len(document.roles[0].overview) == OVERVIEW_MAX
    assert [(w.field, w.item_id) for w in warnings] == [("overview", document.roles[0].id)]


def test_too_many_skills_are_cut_with_a_warning():
    skills = [f"s{i}" for i in range(MAX_STORY_SKILLS + 3)]

    document, warnings = _build(role_content("Payly", content("A", skills=skills)))

    assert len(document.roles[0].stories[0].skills) == MAX_STORY_SKILLS
    assert [w.field for w in warnings] == ["skills"]


def test_stories_past_the_per_role_cap_are_dropped_with_a_count():
    stories = [content(f"Story {i}") for i in range(MAX_STORIES_PER_ROLE + 4)]

    document, warnings = _build(role_content("Payly", *stories))

    assert len(document.roles[0].stories) == MAX_STORIES_PER_ROLE
    assert [(w.reason, w.value) for w in warnings] == [("stories_dropped", "4")]


def test_stories_past_the_total_cap_are_dropped():
    roles = [
        role_content(f"Org {r}", *[content(f"S{r}-{i}") for i in range(MAX_STORIES_PER_ROLE)])
        for r in range(MAX_STORIES_TOTAL // MAX_STORIES_PER_ROLE + 2)
    ]

    document, warnings = _build(*roles)

    assert document.story_count == MAX_STORIES_TOTAL
    assert any(w.reason == "stories_dropped" for w in warnings)


def test_roles_past_the_cap_are_dropped_with_a_count():
    roles = [role_content(f"Org {i}") for i in range(MAX_ROLES + 2)]

    document, warnings = _build(*roles)

    assert len(document.roles) == MAX_ROLES
    assert [(w.reason, w.value) for w in warnings] == [("roles_dropped", "2")]


def test_a_story_with_a_blank_title_is_dropped():
    document, _ = _build(role_content("Payly", content("   "), content("Real")))

    assert [s.title for s in document.roles[0].stories] == ["Real"]


def test_whitespace_only_fields_become_absent():
    document, _ = _build(
        role_content("Payly", content("A", lessons="  ", links=["", "https://e.com"]), role="  ")
    )

    assert document.roles[0].role is None
    assert document.roles[0].stories[0].lessons is None
    assert document.roles[0].stories[0].links == ["https://e.com"]


def test_the_big_picture_fields_are_kept_and_cleaned():
    document, _ = _build(
        story="  I fix reliability problems.  ",
        looking_for="A small remote team",
        themes=["Measure first", "  ", "Fail on purpose"],
        principles=["A number without a method is a guess"],
        skills=["Python", " Kafka "],
    )

    assert document.story == "I fix reliability problems."
    assert document.looking_for == "A small remote team"
    assert document.themes == ["Measure first", "Fail on purpose"]
    assert document.skills == ["Python", "Kafka"]


def test_a_role_with_no_stories_is_kept():
    document, _ = _build(role_content("Moodly", kind="project", overview="A solo AI app"))

    assert document.roles[0].kind == "project"
    assert document.roles[0].stories == []
