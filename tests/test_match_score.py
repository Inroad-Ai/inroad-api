"""The match score (services/match_score.py): skills first-class, read from
the whole resume, every part explained. Pure."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.pipelines.state import ProfileSnapshot
from app.services.match_score import band, person, score_company, score_role
from app.services.preference_fit import Adjustment

PROFILE = ProfileSnapshot(
    target_roles=["Backend Engineer"],
    skills=["Python", "Django", "Kafka"],
    work_history=[
        {
            "title": "Software Engineer",
            "description": "Built Django services on Postgres",
            "start_date": f"Jan {datetime.now(UTC).year - 5}",
            "end_date": f"Dec {datetime.now(UTC).year - 1}",
        }
    ],
    summary="Backend engineer who also runs Docker in production.",
)
WHO = person(PROFILE)


def _parts(match) -> dict[str, str]:
    return {part.name: part.detail for part in match.parts}


def _role(title="Backend Engineer", skills=(), **kwargs):
    return score_role(WHO, title=title, skills=list(skills), posted_at=None, **kwargs)


def test_a_skill_shown_in_your_work_counts_more_than_one_only_listed():
    used = _role(skills=["Django", "PostgreSQL"])
    listed = _role(skills=["Kafka", "Python"])

    assert used.score > listed.score
    assert _parts(used)["Skills"] == "2 of 2 it asks for, 2 shown in your work"
    assert _parts(listed)["Skills"] == "2 of 2 it asks for, listed but not shown in your work"


def test_the_summary_and_another_spelling_count_as_having_the_skill():
    match = _role(skills=["Docker", "PostgreSQL", "Rust"])

    assert match.matched == ("Docker", "PostgreSQL")
    assert match.missing == ("Rust",)


def test_a_skill_another_one_shows_is_not_missing():
    assert _role(skills=["SQL"]).matched == ("SQL",)


def test_missing_skills_pull_the_score_down():
    assert _role(skills=["Django"]).score > _role(skills=["Django", "Rust", "Scala", "Go"]).score


def test_a_part_that_cannot_be_checked_is_neutral_and_says_so():
    unknown = _role()
    weak = _role(skills=["Rust", "Scala"])

    assert _parts(unknown)["Skills"] == "Not listed in this posting"
    assert weak.score < unknown.score < _role(skills=["Django"]).score


def test_without_listed_skills_the_postings_text_is_read_for_yours():
    match = _role(text="We use Python and Kafka")

    assert match.matched == ("kafka", "python")
    assert match.score > _role().score


def test_level_reads_years_from_the_work_history_or_the_summary():
    staff = _role("Staff Backend Engineer")
    stated = person(
        ProfileSnapshot(target_roles=["Backend Engineer"], summary="3+ years building APIs")
    )

    assert _parts(staff)["Level"] == "Staff level, a step from your 5 years"
    assert stated.years == 3.0


def test_a_role_held_before_scores_without_being_a_target():
    match = score_role(
        person(PROFILE.model_copy(update={"work_history": [{"title": "Frontend Developer"}]})),
        title="Frontend Engineer",
        skills=[],
        posted_at=None,
    )

    assert _parts(match)["Role"] == "A kind of role you have done before"


def test_recent_postings_score_higher_and_ratings_show_their_points():
    now = datetime.now(UTC)
    fresh = score_role(WHO, title="Backend Engineer", skills=[], posted_at=now - timedelta(days=3))
    old = score_role(WHO, title="Backend Engineer", skills=[], posted_at=now - timedelta(days=200))
    rated = _role(adjustment=Adjustment(15, "You marked it a good fit"))

    six_weeks = score_role(
        WHO, title="Backend Engineer", skills=[], posted_at=now - timedelta(days=45)
    )
    assert fresh.score > six_weeks.score > old.score
    assert rated.score == _role().score + 15
    assert _parts(rated)["Your ratings"] == "You marked it a good fit (+15)"


def test_bands():
    assert (band(80), band(60), band(40)) == ("strong", "good", "possible")


def test_a_company_scores_from_its_best_role_its_fitting_roles_and_its_stack():
    best = _role(skills=["Django"])

    found = score_company(WHO, best, "Backend Engineer", 3, ["Python", "Go"])

    assert found is not None
    assert {p.name: p.detail for p in found.parts}["Their stack"] == "You know 1 of 2"
    assert score_company(WHO, None, None, 0, ["Python"]) is None


def test_full_stack_spellings_are_the_same_role():
    from app.services.match_score import closeness

    assert closeness("Senior Fullstack Engineer", ["Full Stack Engineer"]) == 1.0
    assert closeness("Front-end Developer", ["Frontend Developer"]) == 1.0
