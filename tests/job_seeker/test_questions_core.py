"""Which questions a new job seeker is asked. Pure: no database, no network."""

from __future__ import annotations

from app.pipelines.job_seeker.core.questions import MAX_QUESTIONS, select_questions
from app.pipelines.job_seeker.core.readiness import Links, assess
from app.pipelines.state import ProfileSnapshot
from app.services.career_fields import FIELDS, field_of


def _ask(
    profile: ProfileSnapshot,
    links: Links | None = None,
    years: float | None = None,
    certificates=(),
):
    links = links or Links()
    field = field_of(profile)[0]
    assessment = assess(profile, links, years=years, field=field, certificates=certificates)
    return select_questions(assessment, profile, links)


def _ids(questions) -> list[str]:
    return [q.id for q in questions]


def test_an_empty_profile_is_offered_an_import_then_the_required_questions():
    questions = _ask(ProfileSnapshot())
    assert _ids(questions) == ["import", "titles", "where", "years"]
    # The import is an offer: the data questions are still capped at three.
    assert len([q for q in questions if q.id != "import"]) == MAX_QUESTIONS
    assert [q.required for q in questions] == [False, True, True, False]


def test_nothing_is_asked_that_the_profile_already_holds():
    profile = ProfileSnapshot(
        target_roles=["Backend Engineer"],
        work_preference=["remote"],
        location="Lahore",
        skills=["a", "b", "c"],
        specialties=["Backend"],
    )
    assert _ids(_ask(profile, years=4.0)) == []


def test_a_resume_with_dated_jobs_removes_the_years_question():
    profile = ProfileSnapshot(
        work_history=[{"title": "Engineer", "start_date": "2020", "end_date": "2024"}]
    )
    assert "years" not in _ids(_ask(profile, years=4.0))


def test_only_the_missing_part_of_where_triggers_the_question():
    profile = ProfileSnapshot(target_roles=["QA"], work_preference=["remote"])
    assert "where" in _ids(_ask(profile, years=3.0))
    profile = ProfileSnapshot(target_roles=["QA"], work_preference=["remote"], location="Lahore")
    assert "where" not in _ids(_ask(profile, years=3.0))


def test_skills_are_asked_when_fewer_than_three_are_known():
    profile = ProfileSnapshot(
        target_roles=["QA"], work_preference=["remote"], location="Lahore", skills=["a"]
    )
    # QA reads as software, where skills come first and the specialty last.
    assert _ids(_ask(profile, years=3.0)) == ["import", "skills", "specialty"]


def test_titles_are_suggested_from_the_resume_without_repeats():
    profile = ProfileSnapshot(
        work_history=[
            {"title": "Backend Engineer"},
            {"title": "backend engineer"},
            {"title": "Platform Engineer"},
            {"title": ""},
        ]
    )
    titles = _ask(profile)[0]
    assert titles.id == "titles"
    assert titles.suggestions == ("Backend Engineer", "Platform Engineer")


def test_the_questions_change_as_answers_arrive():
    profile = ProfileSnapshot()
    first = _ids(_ask(profile))
    profile = ProfileSnapshot(target_roles=["QA"])
    second = _ids(_ask(profile))
    profile = ProfileSnapshot(target_roles=["QA"], work_preference=["remote"], location="Lahore")
    third = _ids(_ask(profile))
    assert first == ["import", "titles", "where", "years"]
    assert second == ["import", "where", "skills", "years"]
    assert third == ["import", "skills", "years", "specialty"]


def test_leaving_places_out_is_offered_only_to_people_shown_roles_abroad_with_room():
    abroad = ProfileSnapshot(
        target_roles=["QA"],
        work_preference=["relocation"],
        regions=["europe"],
        skills=["a", "b", "c"],
        specialties=["QA / Test"],
    )
    assert _ids(_ask(abroad, years=3.0)) == ["leave_out"]

    home = ProfileSnapshot(
        target_roles=["QA"],
        work_preference=["remote"],
        location="L",
        skills=["a", "b", "c"],
        specialties=["QA / Test"],
    )
    assert _ids(_ask(home, years=3.0)) == []

    already = abroad.model_copy(update={"excluded_places": ["IN"]})
    assert _ids(_ask(already, years=3.0)) == []

    full = ProfileSnapshot(work_preference=["relocation"])
    assert "leave_out" not in _ids(_ask(full))


RESUME = ProfileSnapshot(
    work_history=[{"title": "Backend Engineer", "start_date": "2019", "end_date": "2024"}],
    skills=["Python"],
)


def test_with_a_resume_the_questions_build_on_it_and_there_is_no_import_offer():
    questions = _ask(RESUME, years=5.0)
    assert _ids(questions) == ["titles", "where", "skills"]
    by_id = {q.id: q for q in questions}
    assert "Your resume shows Backend Engineer" in by_id["titles"].prompt
    assert "does not say where you can work" in by_id["where"].prompt
    assert "found 1 skill in your resume" in by_id["skills"].prompt


def test_with_a_resume_but_undated_jobs_the_years_question_says_why():
    profile = ProfileSnapshot(work_history=[{"title": "Engineer"}], skills=["a", "b", "c"])
    years = next(q for q in _ask(profile) if q.id == "years")
    assert "could not work your experience out" in years.prompt


def test_with_only_links_the_person_is_offered_a_resume_to_read():
    links = Links(github_url="https://github.com/a")
    questions = _ask(ProfileSnapshot(), links)
    assert questions[0].id == "import"
    assert questions[0].prompt == "Add your resume and we will read the rest from it."
    assert "Your resume shows" not in " ".join(q.prompt for q in questions)


def test_with_nothing_the_first_question_is_the_import_offer():
    questions = _ask(ProfileSnapshot())
    assert questions[0].id == "import"
    assert "Have a resume?" in questions[0].prompt


def test_the_same_gaps_are_asked_differently_for_different_backgrounds():
    resume = {q.id: q.prompt for q in _ask(RESUME, years=5.0)}
    bare_profile = ProfileSnapshot(
        target_roles=["QA"], work_preference=["remote"], location="L", skills=["a"]
    )
    bare = {q.id: q.prompt for q in _ask(bare_profile, years=3.0)}
    assert resume["skills"] != bare["skills"]
    # The resume cannot say where someone can work, so the prompt says so.
    where_gap = ProfileSnapshot(target_roles=["QA"], work_history=RESUME.work_history)
    bare_where = ProfileSnapshot(target_roles=["QA"])
    with_resume = {q.id: q.prompt for q in _ask(where_gap, years=3.0)}
    without = {q.id: q.prompt for q in _ask(bare_where, years=3.0)}
    assert with_resume["where"] != without["where"]


READY_TO_SEARCH = {"work_preference": ["onsite"], "location": "Lahore"}


def test_a_nurse_is_asked_what_a_nursing_recruiter_asks_in_that_order():
    nurse = ProfileSnapshot(target_roles=["Registered Nurse"], **READY_TO_SEARCH)
    questions = _ask(nurse)
    assert _ids(questions) == ["import", "credentials", "specialty", "years"]
    licence = questions[1]
    assert "nursing licence" in licence.prompt
    assert "PNC" in (licence.where_hint or "")
    assert ("ICU / Critical care", "ICU / Critical care") in questions[2].options
    assert "github" not in " ".join(q.prompt.lower() for q in questions)


def test_a_designer_is_asked_for_a_portfolio_first():
    designer = ProfileSnapshot(target_roles=["Product Designer"], **READY_TO_SEARCH)
    assert _ids(_ask(designer)) == ["import", "portfolio", "specialty", "skills"]


def test_a_civil_engineer_gets_an_engineering_registration_question():
    engineer = ProfileSnapshot(target_roles=["Site Engineer"], **READY_TO_SEARCH)
    questions = {q.id: q for q in _ask(engineer)}
    assert "PEC" in (questions["credentials"].where_hint or "")
    skills = _ask(engineer, years=2.0, certificates=[{"name": "PEC Registered Engineer"}])
    assert next(q for q in skills if q.id == "skills").placeholder == "e.g. AutoCAD"


def test_shifts_are_asked_where_the_work_runs_in_shifts():
    chef = ProfileSnapshot(target_roles=["Sous Chef"], specialties=["Culinary"], **READY_TO_SEARCH)
    shifts = next(q for q in _ask(chef) if q.id == "shifts")
    assert ("night", "Night") in shifts.options


def test_a_title_that_names_no_field_gets_a_one_tap_field_question():
    unclear = ProfileSnapshot(target_roles=["Engineer"], **READY_TO_SEARCH)
    field = next(q for q in _ask(unclear) if q.id == "field")
    assert len(field.options) == len(FIELDS)
