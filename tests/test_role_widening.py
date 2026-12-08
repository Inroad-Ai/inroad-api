import pytest

from app.pipelines.state import ProfileSnapshot
from app.schemas.sourcing import SourcingDiscoveredPosting
from app.services.match_fit import role_fit
from app.services.match_suggestions import MAX_SUGGESTIONS, suggest
from app.services.role_widening import adjacent_roles

TARGETS = [
    "Backend Engineer",
    "Frontend Engineer",
    "Full Stack Engineer",
    "Machine Learning Engineer",
    "Data Engineer",
    "DevOps Engineer",
    "Software Engineer",
    "Product Manager",
    "UX Designer",
]


def _posting(title: str) -> SourcingDiscoveredPosting:
    return SourcingDiscoveredPosting(title=title, url="https://x/1", locations=["Remote"])


@pytest.mark.parametrize("target", TARGETS)
def test_every_widened_title_already_passes_the_role_check(target):
    profile = ProfileSnapshot(target_roles=[target])
    for title in adjacent_roles([target]):
        assert role_fit(profile, _posting(title)).ok, f"{title} for {target}"


@pytest.mark.parametrize(
    ("targets", "widened"),
    [
        (["Backend Engineer"], ["Full Stack Engineer", "Software Engineer"]),
        (["Full Stack Engineer"], ["Frontend Engineer", "Backend Engineer", "Software Engineer"]),
        (["Backend Engineer", "Full Stack Engineer"], ["Frontend Engineer", "Software Engineer"]),
        (["Machine Learning Engineer"], []),
        (["Software Engineer"], []),
    ],
)
def test_widening_adds_only_what_the_target_accepts(targets, widened):
    assert adjacent_roles(targets) == widened


def test_widening_is_capped():
    assert adjacent_roles(["Frontend Engineer", "Backend Engineer"], limit=1) == [
        "Full Stack Engineer"
    ]


PERSON = ProfileSnapshot(
    target_roles=["Backend Engineer"], work_preference=["remote"], location="Lahore, Pakistan"
)


def test_suggestions_point_at_the_persons_own_profile():
    lines = suggest(PERSON, {"fit.location": 7, "fit.different role": 2})
    assert lines[0].startswith("7 openings were not open where you can work.")
    assert "Open to relocation" in lines[0]
    assert "such as Full Stack Engineer" in lines[1]


def test_a_person_already_open_to_moving_is_not_told_to_turn_it_on():
    moving = PERSON.model_copy(
        update={"work_preference": ["remote", "relocation"], "regions": ["uk"]}
    )
    assert suggest(moving, {"fit.location": 4}) == []


def test_relocation_without_regions_asks_for_regions():
    moving = PERSON.model_copy(update={"work_preference": ["remote", "relocation"]})
    assert "Pick the regions" in suggest(moving, {"fit.location": 1})[0]


def test_wrong_level_and_missing_skills_are_named():
    lines = suggest(PERSON, {"fit.senior role": 3, "fit.none of the skills it asks for": 1})
    assert lines[0].startswith("3 openings were the wrong level")
    assert lines[1].startswith("1 opening asked for skills you do not list")


def test_nothing_found_at_all_still_gets_a_next_step():
    assert suggest(PERSON, {"sourcing.no_matching_posting": 5}) == [
        "Few open roles matched your titles. Try a more common title for the role."
    ]
    assert suggest(PERSON, {}) == []


def test_suggestions_are_capped_and_the_biggest_comes_first():
    lines = suggest(
        PERSON,
        {
            "fit.location": 1,
            "fit.different role": 9,
            "fit.senior role": 5,
            "fit.none of the skills it asks for": 3,
        },
    )
    assert len(lines) == MAX_SUGGESTIONS
    assert lines[0].startswith("9 openings were a different kind of role")
