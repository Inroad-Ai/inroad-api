"""Projects, the non-technical kinds, strengths with evidence, recognition and
the extra big-picture fields: the data shape, the merge, the build, the number
check, and one end-to-end read."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from app.core.career_arc_limits import (
    DETAIL_MAX,
    HOW_IT_SHOWS_MAX,
    MAX_EVIDENCE,
    MAX_RECOGNITION,
    MAX_STRENGTHS,
    MAX_TEAM_SIZE,
    NOT_LOOKING_FOR_MAX,
    WORKING_STYLE_MAX,
)
from app.schemas.career_arc import (
    CareerArcDocument,
    CareerArcExtraction,
    CareerArcRole,
    CareerArcStrength,
    RecognitionContent,
    StrengthContent,
    WorkingStyle,
)
from app.services.career_arc_build import build_document, stories_of
from app.services.career_arc_checks import find_unsupported_role_numbers
from app.services.career_arc_merge import merge_extractions
from app.services.career_arc_parse import parse_career_arc_text
from tests.career_arc_builders import (
    FakeProvider,
    content,
    document,
    recognition,
    role,
    role_content,
    story,
    strength,
)


def _build(*roles, **fields):
    return build_document(CareerArcExtraction(roles=list(roles), **fields))


# ------------------------------------------------------------------ data shape


@pytest.mark.parametrize(
    "kind", ["job", "project", "open_source", "education", "organization", "volunteering", "giving"]
)
def test_every_kind_is_accepted(kind):
    assert role("Acme", kind=kind).kind == kind


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValidationError):
        role("Acme", kind="hobby")


def test_a_project_carries_its_own_details():
    item = role(
        "Moodly",
        kind="project",
        status="in_progress",
        ownership="solo",
        team_size=1,
        audience="About 40 beta users",
        links=["https://github.com/x/moodly"],
        is_current=True,
    )

    assert (item.status, item.ownership, item.team_size, item.is_current) == (
        "in_progress",
        "solo",
        1,
        True,
    )


@pytest.mark.parametrize("fields", [{"status": "dead"}, {"ownership": "boss"}])
def test_a_project_status_or_ownership_outside_the_list_is_refused(fields):
    with pytest.raises(ValidationError):
        role("Moodly", **fields)


@pytest.mark.parametrize("team_size", [-1, MAX_TEAM_SIZE + 1])
def test_a_team_size_out_of_range_is_refused(team_size):
    with pytest.raises(ValidationError):
        role("Moodly", team_size=team_size)


@pytest.mark.parametrize("field", ["audience", "cause", "commitment", "reach"])
def test_an_over_long_role_detail_is_refused(field):
    with pytest.raises(ValidationError):
        role("Society", **{field: "x" * (DETAIL_MAX + 1)})


def test_an_organization_carries_cause_commitment_and_reach():
    item = role(
        "UMT Computing Society",
        kind="organization",
        cause="Help first-year students learn to code",
        commitment="4 hours a week",
        reach="120 students",
    )

    assert item.reach == "120 students"


def test_a_strength_points_at_stories_that_exist():
    item = story("Onboarding 4 interns")

    arc = document(role("Intimec", item), strengths=[strength("Mentoring", item)])

    assert arc.strengths[0].evidence == [item.id]


def test_a_strength_pointing_at_a_missing_story_is_refused():
    with pytest.raises(ValidationError):
        document(role("Intimec", story("Real")), strengths=[strength("Mentoring", story("Gone"))])


def test_a_strength_may_point_at_a_story_in_any_role():
    first, second = story("A"), story("B")

    arc = document(
        role("Work", first),
        role("Society", second, kind="organization"),
        strengths=[strength("Leadership", first, second)],
    )

    assert len(arc.strengths[0].evidence) == 2


def test_a_strength_with_too_much_evidence_is_refused():
    with pytest.raises(ValidationError):
        CareerArcStrength(id=uuid.uuid4(), skill="X", evidence=[uuid.uuid4()] * (MAX_EVIDENCE + 1))


def test_a_strength_text_over_its_limit_is_refused():
    with pytest.raises(ValidationError):
        CareerArcStrength(id=uuid.uuid4(), skill="X", how_it_shows="h" * (HOW_IT_SHOWS_MAX + 1))


def test_ids_stay_unique_across_strengths_and_recognition_too():
    item = story("A")
    clash = CareerArcStrength(id=item.id, skill="X", evidence=[item.id])

    with pytest.raises(ValidationError):
        document(role("Work", item), strengths=[clash])


def test_too_many_strengths_or_recognition_items_are_refused():
    item = story("A")
    many = [strength(f"S{i}", item) for i in range(MAX_STRENGTHS + 1)]

    with pytest.raises(ValidationError):
        document(role("Work", item), strengths=many)
    with pytest.raises(ValidationError):
        CareerArcDocument(recognition=[recognition(f"R{i}") for i in range(MAX_RECOGNITION + 1)])


def test_the_big_picture_extras_are_limited():
    with pytest.raises(ValidationError):
        CareerArcDocument(not_looking_for="n" * (NOT_LOOKING_FOR_MAX + 1))
    with pytest.raises(ValidationError):
        CareerArcDocument(working_style=WorkingStyle(drains="d" * (WORKING_STYLE_MAX + 1)))


def test_an_arc_with_none_of_the_new_parts_is_still_valid():
    arc = document(role("Payly", story()))

    assert arc.strengths == [] and arc.recognition == [] and arc.not_looking_for is None


# ------------------------------------------------------------------ merge


def test_project_details_are_filled_in_from_a_later_section():
    first = CareerArcExtraction(roles=[role_content("Moodly", content("A"), kind="project")])
    second = CareerArcExtraction(
        roles=[role_content("Moodly", content("B"), status="live", team_size=1, links=["u"])]
    )

    merged = merge_extractions([first, second]).roles[0]

    assert (merged.status, merged.team_size, merged.links) == ("live", 1, ["u"])


def test_a_role_is_still_going_if_any_section_says_so():
    first = CareerArcExtraction(roles=[role_content("Society", content("A"))])
    second = CareerArcExtraction(roles=[role_content("Society", content("B"), is_current=True)])

    assert merge_extractions([first, second]).roles[0].is_current is True


def test_recognition_is_joined_without_duplicates():
    one = CareerArcExtraction(recognition=[RecognitionContent(title="ICPC Asia Topi", year="2024")])
    two = CareerArcExtraction(
        recognition=[
            RecognitionContent(title="icpc asia topi"),
            RecognitionContent(title="Hackathon runner-up"),
        ]
    )

    merged = merge_extractions([one, two]).recognition

    assert [item.title for item in merged] == ["ICPC Asia Topi", "Hackathon runner-up"]


def test_suggested_strengths_join_their_evidence_across_sections():
    one = CareerArcExtraction(strengths=[StrengthContent(skill="Mentoring", evidence_titles=["A"])])
    two = CareerArcExtraction(
        strengths=[
            StrengthContent(
                skill="mentoring", how_it_shows="I teach juniors", evidence_titles=["B"]
            )
        ]
    )

    merged = merge_extractions([one, two]).strengths

    assert len(merged) == 1
    assert merged[0].evidence_titles == ["A", "B"]
    assert merged[0].how_it_shows == "I teach juniors"


def test_the_first_working_style_answer_and_not_looking_for_win():
    one = CareerArcExtraction(
        working_style=WorkingStyle(feedback="Direct and early"), not_looking_for="No on-call"
    )
    two = CareerArcExtraction(
        working_style=WorkingStyle(feedback="Other", drains="Long meetings"),
        not_looking_for="Something else",
    )

    merged = merge_extractions([one, two])

    assert merged.working_style.feedback == "Direct and early"
    assert merged.working_style.drains == "Long meetings"
    assert merged.not_looking_for == "No on-call"


# ------------------------------------------------------------------ build


def test_stories_in_giving_and_other_chapters_start_hidden_from_outreach():
    document_, _ = _build(
        role_content("Fund", content("Paid fees"), kind="giving"),
        role_content("Misc", content("Odd thing"), kind="other"),
        role_content("Society", content("Ran events"), kind="organization"),
        role_content("Payly", content("Queue")),
    )

    flags = {s.title: s.use_in_outreach for s in stories_of(document_)}

    assert flags == {
        "Paid fees": False,
        "Odd thing": False,
        "Ran events": True,
        "Queue": True,
    }


def test_a_suggested_strength_points_at_the_stories_it_named():
    document_, _ = _build(
        role_content("Intimec", content("Onboarding 4 interns")),
        role_content("Society", content("Weekly coding clinic"), kind="organization"),
        strengths=[
            StrengthContent(
                skill="Mentoring",
                how_it_shows="I teach juniors",
                evidence_titles=["Onboarding 4 interns", "weekly coding clinic"],
            )
        ],
    )

    item = document_.strengths[0]
    by_title = {s.title: s.id for s in stories_of(document_)}
    assert item.source == "suggested"
    assert item.evidence == [by_title["Onboarding 4 interns"], by_title["Weekly coding clinic"]]


def test_a_suggestion_with_no_matching_story_is_dropped_and_counted():
    document_, warnings = _build(
        role_content("Intimec", content("Real story")),
        strengths=[
            StrengthContent(skill="Mentoring", evidence_titles=["Not a story"]),
            StrengthContent(skill="Writing", evidence_titles=["Real story"]),
        ],
    )

    assert [s.skill for s in document_.strengths] == ["Writing"]
    assert [(w.reason, w.value) for w in warnings] == [("strengths_dropped", "1")]


def test_a_suggestion_names_each_story_once_and_at_most_the_limit():
    titles = [f"Story {i}" for i in range(MAX_EVIDENCE + 3)]

    document_, _ = _build(
        role_content("Work", *[content(t) for t in titles]),
        strengths=[StrengthContent(skill="Ownership", evidence_titles=[*titles, titles[0]])],
    )

    assert len(document_.strengths[0].evidence) == MAX_EVIDENCE


def test_recognition_gets_ids_and_keeps_its_kind():
    document_, _ = _build(
        recognition=[
            RecognitionContent(title="ICPC Asia Topi", issuer="ICPC", year="2024", kind="ranking"),
            RecognitionContent(title="   "),
        ]
    )

    assert [(r.title, r.kind) for r in document_.recognition] == [("ICPC Asia Topi", "ranking")]


def test_too_much_recognition_is_cut():
    items = [RecognitionContent(title=f"Award {i}") for i in range(MAX_RECOGNITION + 5)]

    document_, _ = _build(recognition=items)

    assert len(document_.recognition) == MAX_RECOGNITION


def test_the_big_picture_extras_are_trimmed_with_a_warning():
    document_, warnings = _build(
        not_looking_for="n" * (NOT_LOOKING_FOR_MAX + 5),
        working_style=WorkingStyle(
            feedback="  Early and direct  ", drains="d" * (WORKING_STYLE_MAX + 5)
        ),
    )

    assert len(document_.not_looking_for) == NOT_LOOKING_FOR_MAX
    assert document_.working_style.feedback == "Early and direct"
    assert len(document_.working_style.drains) == WORKING_STYLE_MAX
    assert ("not_looking_for", "trimmed") in [(w.field, w.reason) for w in warnings]


def test_role_details_are_trimmed_and_an_impossible_team_size_is_dropped():
    document_, warnings = _build(
        role_content("Society", reach="r" * (DETAIL_MAX + 3), team_size=-5, kind="organization")
    )

    item = document_.roles[0]
    assert len(item.reach) == DETAIL_MAX
    assert item.team_size is None
    assert [(w.field, w.item_id) for w in warnings] == [("reach", item.id)]


def test_project_details_survive_the_build():
    document_, _ = _build(
        role_content(
            "Moodly", kind="project", status="live", ownership="solo", team_size=1, is_current=True
        )
    )

    item = document_.roles[0]
    assert (item.status, item.ownership, item.team_size, item.is_current) == (
        "live",
        "solo",
        1,
        True,
    )


# ------------------------------------------------------------------ number check


def test_a_reach_number_not_in_the_document_is_flagged():
    item = role("Society", kind="organization", reach="Helped 500 students")

    warnings = find_unsupported_role_numbers([item], "We helped 120 students")

    assert [(w.field, w.value) for w in warnings] == [("reach", "500")]
    assert warnings[0].item_id == item.id


def test_a_role_number_found_in_the_document_passes():
    item = role("Society", commitment="4 hours a week", audience="About 40 users")

    assert find_unsupported_role_numbers([item], "4 hours a week for 40 users") == []


# ------------------------------------------------------------------ one end-to-end read


async def test_a_read_returns_chapters_of_every_kind_and_evidence_backed_strengths():
    def answer(section: str, number: int) -> CareerArcExtraction:
        return CareerArcExtraction(
            roles=[
                role_content("Intimec", content("Onboarding 4 interns")),
                role_content(
                    "UMT Computing Society",
                    content("Weekly coding clinic", outcome="120 students over 2 years"),
                    kind="organization",
                    reach="120 students",
                ),
                role_content("Scholarship fund", content("Paid fees"), kind="giving"),
            ],
            strengths=[
                StrengthContent(
                    skill="Mentoring",
                    evidence_titles=["Onboarding 4 interns", "Weekly coding clinic"],
                )
            ],
            recognition=[RecognitionContent(title="ICPC Asia Topi", kind="ranking")],
            not_looking_for="No on-call",
        )

    text = "Onboarding 4 interns. Weekly coding clinic for 120 students over 2 years. Paid fees."
    result = await parse_career_arc_text(text, provider=FakeProvider(answer))

    arc = result.document
    assert [r.kind for r in arc.roles] == ["job", "organization", "giving"]
    assert [s.use_in_outreach for r in arc.roles for s in r.stories] == [True, True, False]
    assert len(arc.strengths) == 1 and len(arc.strengths[0].evidence) == 2
    assert arc.recognition[0].title == "ICPC Asia Topi"
    assert arc.not_looking_for == "No on-call"
    assert result.warnings == []


def test_the_role_class_accepts_the_new_fields_directly():
    assert CareerArcRole(id=uuid.uuid4(), kind="giving", cause="Fees").cause == "Fees"
