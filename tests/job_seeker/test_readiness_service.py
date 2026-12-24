"""Readiness from a saved profile, and answers saved back into it. Runs against
the real Postgres test database, each test in its own rolled-back transaction."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.core.settings import settings
from app.journeys.job_seeker import readiness_routes
from app.pipelines.job_seeker.schemas.readiness import QuestionAnswers, WhereAnswer
from app.pipelines.job_seeker.services import readiness as service
from app.schemas.profile import ProfileUpsert
from app.services import match_fit
from app.services import profile as profile_service
from tests.helpers import make_user


async def _profile(db, user_id, **fields):
    await profile_service.save_profile(
        db,
        user_id=user_id,
        data=ProfileUpsert(first_name="Ada", last_name="L", email="ada@example.com", **fields),
    )


async def test_no_profile_is_not_ready_and_creates_nothing(db_session):
    user = await make_user(db_session, "none@readiness.test")
    result = await service.get_readiness(db_session, user_id=user)
    assert not result.ready_to_search
    assert [q.id for q in result.questions] == ["import", "titles", "where", "years"]
    assert result.background == "none"
    assert await profile_service.has_profile(db_session, user_id=user) is False


async def test_a_resume_removes_what_it_already_answers(db_session):
    user = await make_user(db_session, "resume@readiness.test")
    await _profile(
        db_session,
        user,
        skills=["Python", "Postgres", "Docker"],
        work_history=[{"title": "Backend Engineer", "start_date": "2019", "end_date": "2024"}],
    )
    result = await service.get_readiness(db_session, user_id=user)
    ids = [q.id for q in result.questions]
    # The field is read from the past title, so its specialty is asked too.
    assert ids == ["titles", "where", "specialty"]
    assert result.field is not None and result.field.key == "software"
    assert result.field.source == "detected"
    assert result.background == "resume"
    assert result.questions[0].suggestions == ["Backend Engineer"]
    assert "Your resume shows Backend Engineer" in result.questions[0].prompt


async def test_answers_are_saved_and_the_next_questions_follow(db_session):
    user = await make_user(db_session, "answers@readiness.test")
    await _profile(db_session, user)

    after_roles = await service.save_answers(
        db_session, user_id=user, answers=QuestionAnswers(roles=["Data Analyst", "data analyst"])
    )
    assert [q.id for q in after_roles.questions if q.id != "import"][:2] == ["where", "skills"]

    after_where = await service.save_answers(
        db_session,
        user_id=user,
        answers=QuestionAnswers(
            where=WhereAnswer(location="Dubai, UAE", work_preference=["onsite"])
        ),
    )
    assert after_where.ready_to_search
    assert "titles" not in [q.id for q in after_where.questions]

    saved = await service.get_readiness(db_session, user_id=user)
    assert saved.score == after_where.score


async def test_stated_years_feed_the_seniority_rule_only_without_dated_jobs(db_session):
    user = await make_user(db_session, "years@readiness.test")
    await _profile(db_session, user)
    await service.save_answers(db_session, user_id=user, answers=QuestionAnswers(years=6))
    snapshot = await profile_service.find_snapshot(db_session, user_id=user)
    assert snapshot is not None
    assert match_fit.experience_years(snapshot) == 6.0

    dated = snapshot.model_copy(
        update={"work_history": [{"start_date": "2022-01", "end_date": "2023-01"}]}
    )
    assert match_fit.experience_years(dated) != 6.0


async def test_stated_years_age_from_when_they_were_given(db_session):
    user = await make_user(db_session, "aging@readiness.test")
    await _profile(db_session, user)
    await service.save_answers(db_session, user_id=user, answers=QuestionAnswers(years=3))
    snapshot = await profile_service.find_snapshot(db_session, user_id=user)
    assert snapshot is not None and snapshot.stated_years_at is not None
    stamped = snapshot.stated_years_at
    later = stamped + timedelta(days=730)
    assert match_fit.experience_years(snapshot, now=later) == 5.0

    # Saving the same answer again keeps the original date.
    await service.save_answers(db_session, user_id=user, answers=QuestionAnswers(years=3))
    again = await profile_service.find_snapshot(db_session, user_id=user)
    assert again is not None and again.stated_years_at == stamped


def test_an_empty_list_of_roles_is_refused():
    with pytest.raises(ValidationError):
        QuestionAnswers(roles=[])


async def test_skills_are_added_without_losing_the_rest_of_the_resume(db_session):
    user = await make_user(db_session, "skills@readiness.test")
    await _profile(
        db_session, user, skills=["Python"], summary="Backend engineer.", target_roles=["QA"]
    )
    await service.save_answers(
        db_session, user_id=user, answers=QuestionAnswers(skills=["python", "Go"])
    )
    snapshot = await profile_service.find_snapshot(db_session, user_id=user)
    assert snapshot is not None
    assert snapshot.skills == ["Python", "Go"]
    assert snapshot.summary == "Backend engineer."


async def test_answers_need_a_saved_profile(db_session):
    user = await make_user(db_session, "noprofile@readiness.test")
    with pytest.raises(AppError) as raised:
        await service.save_answers(db_session, user_id=user, answers=QuestionAnswers(roles=["QA"]))
    assert raised.value.code == "profile_required"


def test_the_routes_answer_404_while_the_flag_is_off(monkeypatch):
    monkeypatch.setattr(settings, "job_seeker_readiness_enabled", False)
    with pytest.raises(AppError) as raised:
        readiness_routes._enabled()
    assert raised.value.status_code == 404
    monkeypatch.setattr(settings, "job_seeker_readiness_enabled", True)
    readiness_routes._enabled()


def test_bad_answers_are_refused():
    with pytest.raises(ValueError):
        QuestionAnswers(years=-1)
    with pytest.raises(ValueError):
        QuestionAnswers(roles=["a", "b", "c", "d", "e"])
    with pytest.raises(ValueError):
        QuestionAnswers(excluded_places=["Atlantis"])
    with pytest.raises(ValueError):
        WhereAnswer(work_preference=[])


def test_the_routes_declare_the_goal_in_their_path():
    """The typed web client can only send what the schema declares."""
    from app.main import app

    for path, method in (
        ("/api/goals/{goal_id}/job-seeker/readiness", "get"),
        ("/api/goals/{goal_id}/job-seeker/readiness/answers", "post"),
    ):
        params = app.openapi()["paths"][path][method]["parameters"]
        assert {"name": "goal_id", "in": "path"}.items() <= next(
            p for p in params if p["name"] == "goal_id"
        ).items()


async def test_another_persons_goal_is_not_found(db_session):
    from starlette.requests import Request

    from app.journeys.job_seeker.scope import current_goal_id
    from tests.goal_helpers import goal_id_for

    owner = await make_user(db_session, "readiness-owner@example.com")
    stranger = await make_user(db_session, "readiness-stranger@example.com")
    goal = await goal_id_for(db_session, owner)
    request = Request({"type": "http", "path_params": {"goal_id": str(goal)}, "headers": []})
    assert await current_goal_id(request, user_id=owner, db=db_session) == goal
    with pytest.raises(AppError) as raised:
        await current_goal_id(request, user_id=stranger, db=db_session)
    assert raised.value.status_code == 404


async def test_a_nurse_answers_licence_unit_and_shifts(db_session):
    user = await make_user(db_session, "nurse@readiness.test")
    await _profile(
        db_session,
        user,
        target_roles=["Registered Nurse"],
        work_preference=["onsite"],
        location="Lahore, Pakistan",
        certificates=[{"name": "BLS", "issuer": "AHA"}],
    )
    before = await service.get_readiness(db_session, user_id=user)
    assert before.field is not None and before.field.key == "nursing"
    assert before.field.asks_shifts
    # BLS already counts as a credential; the unit and years are what is left.
    assert [q.id for q in before.questions][:3] == ["import", "specialty", "years"]

    after = await service.save_answers(
        db_session,
        user_id=user,
        answers=QuestionAnswers(
            credentials=[{"name": "Registered Nurse", "where": "PNC Pakistan"}, {"name": "bls"}],
            specialties=["ICU / Critical care"],
            shifts=["night", "night", "rotating"],
            years=4,
        ),
    )
    stored = await profile_service.get_profile(db_session, user_id=user)
    certificates = stored.resume_parsed_json["certificates"]
    assert [c["name"] for c in certificates] == ["BLS", "Registered Nurse"]
    assert certificates[0]["issuer"] == "AHA"
    assert certificates[1]["issuer"] == "PNC Pakistan"
    assert stored.specialties == ["ICU / Critical care"]
    assert stored.shifts == ["night", "rotating"]
    assert not {"credentials", "specialty", "shifts", "years"} & {g.key for g in after.gaps}


async def test_a_picked_field_is_kept_and_null_goes_back_to_detection(db_session):
    user = await make_user(db_session, "field@readiness.test")
    await _profile(db_session, user, target_roles=["Engineer"])
    unclear = await service.get_readiness(db_session, user_id=user)
    assert unclear.field is None
    assert "field" in [q.id for q in unclear.questions]
    assert len(unclear.field_options) > 20

    picked = await service.save_answers(
        db_session, user_id=user, answers=QuestionAnswers(field="electrical_engineering")
    )
    assert picked.field is not None and picked.field.source == "chosen"
    assert "credentials" in [q.id for q in picked.questions]

    reset = await service.save_answers(
        db_session, user_id=user, answers=QuestionAnswers(field=None)
    )
    assert reset.field is None


async def test_a_designer_portfolio_link_is_saved(db_session):
    user = await make_user(db_session, "designer@readiness.test")
    await _profile(db_session, user, target_roles=["Product Designer"])
    after = await service.save_answers(
        db_session, user_id=user, answers=QuestionAnswers(portfolio_url="behance.net/ada")
    )
    stored = await profile_service.get_profile(db_session, user_id=user)
    assert stored.portfolio_url == "https://behance.net/ada"
    assert not after.questions or after.questions[0].id != "portfolio"


@pytest.mark.parametrize(
    "answers",
    [
        {"field": "astrology"},
        {"credentials": [{"name": "   "}]},
        {"credentials": [{"name": "x" * 81}]},
        {"shifts": ["graveyard"]},
        {"specialties": [f"s{i}" for i in range(7)]},
        {"portfolio_url": "not a link"},
    ],
)
def test_bad_field_answers_are_refused(answers):
    with pytest.raises(ValidationError):
        QuestionAnswers(**answers)


async def test_the_profile_form_keeps_field_answers_it_does_not_send(db_session):
    user = await make_user(db_session, "form@readiness.test")
    await _profile(
        db_session,
        user,
        target_roles=["Chef"],
        career_field="hospitality",
        specialties=["Pastry"],
        shifts=["evenings"],
        stated_years=5,
    )
    first = await profile_service.get_profile(db_session, user_id=user)
    stamped = first.stated_years_at
    assert stamped is not None
    # A form save that leaves the new fields out, or re-sends the same years.
    await _profile(db_session, user, target_roles=["Head Chef"], stated_years=5)
    again = await profile_service.get_profile(db_session, user_id=user)
    assert again.career_field == "hospitality"
    assert again.specialties == ["Pastry"]
    assert again.shifts == ["evenings"]
    assert again.stated_years_at == stamped
    await _profile(db_session, user, stated_years=None, career_field=None)
    cleared = await profile_service.get_profile(db_session, user_id=user)
    assert cleared.stated_years is None and cleared.stated_years_at is None
    assert cleared.career_field is None
