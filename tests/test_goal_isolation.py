import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.db import companies as companies_db
from app.db import match_ratings as ratings_db
from app.db import notifications as notifications_db
from app.db import outreach as outreach_db
from app.db import people as people_db
from app.db import pipeline_run as pipeline_run_db
from app.db import research_run as research_run_db
from app.db import today_item_states as states_db
from app.goals import db as goals_db
from app.models.base import Base
from app.models.company import Company
from app.models.match_rating import MatchRating
from app.models.notification import Notification
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person as PersonModel
from app.models.person_outcome import PersonOutcome
from app.models.research_run import ResearchRun
from app.models.today_item_state import TodayItemState
from app.schemas.company import CompanySort
from app.schemas.dossier import Person, PersonRole
from tests.helpers import make_user

GOAL_TABLES = (
    Company,
    PersonModel,
    OutreachDraft,
    PersonOutcome,
    MatchRating,
    TodayItemState,
    Notification,
    ResearchRun,
)


async def _goal(db, user_id, title):
    return await goals_db.create_goal(
        db, user_id=user_id, journey="job_seeker", title=title, intent={"note": title}
    )


async def _fill(db, user_id, goal_id, domain="shared.com"):
    """One of everything a goal owns, all on the same domain."""
    company = await companies_db.upsert_company(
        db, user_id=user_id, goal_id=goal_id, domain=domain, values={"homepage_title": "Co"}
    )
    await research_run_db.insert_research_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        company_id=company.id,
        raw_response={},
        partial=False,
        from_cache=False,
        elapsed_ms=1,
    )
    [person] = await people_db.upsert_people(
        db,
        user_id=user_id,
        goal_id=goal_id,
        company_id=company.id,
        people=[
            Person(
                name="Jane Doe", role_category=PersonRole.founder, title="CEO", source="team-page"
            )
        ],
    )
    await outreach_db.upsert_drafts(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person.id,
        drafts=[{"channel": "email", "sequence_index": 0, "subject": "s", "body": "b"}],
    )
    db.add(PersonOutcome(user_id=user_id, goal_id=goal_id, person_id=person.id, outcome="no_reply"))
    await ratings_db.upsert(
        db,
        user_id=user_id,
        goal_id=goal_id,
        company_id=company.id,
        role_key="",
        values={"verdict": "up", "reasons": [], "skills": []},
    )
    await states_db.snooze(
        db,
        user_id=user_id,
        goal_id=goal_id,
        company_id=company.id,
        kind="reply",
        until=datetime.now(UTC) + timedelta(days=1),
    )
    assert await notifications_db.add(
        db,
        values={
            "user_id": user_id,
            "goal_id": goal_id,
            "match_id": uuid.uuid4(),
            "signal_id": uuid.uuid4(),
            "domain": domain,
            "kind": "hiring_fit",
            "signal_type": "job",
            "provider": "ats",
            "title": "t",
            "url": "https://x.test",
            "score": 0.5,
        },
    )
    run = await pipeline_run_db.create_pipeline_run(
        db, user_id=user_id, goal_id=goal_id, kind="company_match"
    )
    await db.commit()
    return company, person, run


async def _counts(db, user_id, goal_id):
    return {
        model.__tablename__: await db.scalar(
            select(func.count())
            .select_from(model)
            .where(model.user_id == user_id, model.goal_id == goal_id)
        )
        for model in (*GOAL_TABLES,)
    }


async def test_the_same_domain_in_two_goals_stays_separate(db_session):
    user_id = await make_user(db_session, "iso1@example.com")
    goal_a = await _goal(db_session, user_id, "A")
    goal_b = await _goal(db_session, user_id, "B")
    company_a, person_a, _ = await _fill(db_session, user_id, goal_a.id)
    company_b, person_b, _ = await _fill(db_session, user_id, goal_b.id)

    assert company_a.id != company_b.id
    assert (
        await companies_db.get_company(
            db_session, user_id=user_id, goal_id=goal_b.id, company_id=company_a.id
        )
        is None
    )
    assert (
        await people_db.get_person(
            db_session, user_id=user_id, goal_id=goal_b.id, person_id=person_a.id
        )
        is None
    )
    assert (
        await outreach_db.list_drafts(
            db_session, user_id=user_id, goal_id=goal_b.id, person_id=person_a.id
        )
        == []
    )
    assert await research_run_db.list_research_runs(
        db_session, user_id=user_id, goal_id=goal_b.id, company_id=company_a.id, limit=10
    ) == ([], 0)
    assert (
        await ratings_db.for_company(
            db_session, user_id=user_id, goal_id=goal_b.id, company_id=company_a.id
        )
        == []
    )
    assert await notifications_db.unread_count(db_session, user_id=user_id, goal_id=goal_a.id) == 1
    page = await companies_db.list_companies(
        db_session,
        user_id=user_id,
        goal_id=goal_a.id,
        search=None,
        stage=None,
        sort=CompanySort.updated_desc,
        page=1,
        page_size=25,
    )
    assert [c.id for c in page[0]] == [company_a.id]
    assert await companies_db.list_domains(db_session, user_id=user_id, goal_id=goal_b.id) == {
        "shared.com"
    }
    assert await states_db.list_for_user(db_session, user_id=user_id, goal_id=goal_a.id)
    assert (
        await companies_db.update_company(
            db_session,
            user_id=user_id,
            goal_id=goal_b.id,
            company_id=company_a.id,
            values={"notes": "x"},
        )
        is None
    )


async def test_deleting_a_goal_removes_what_it_owns_and_nothing_else(db_session):
    user_id = await make_user(db_session, "iso2@example.com")
    other_user = await make_user(db_session, "iso3@example.com")
    goal_a = await _goal(db_session, user_id, "A")
    goal_b = await _goal(db_session, user_id, "B")
    goal_o = await _goal(db_session, other_user, "O")
    for goal, owner in ((goal_a, user_id), (goal_b, user_id), (goal_o, other_user)):
        await _fill(db_session, owner, goal.id)
    before_b = await _counts(db_session, user_id, goal_b.id)
    before_o = await _counts(db_session, other_user, goal_o.id)
    assert all(count == 1 for count in before_b.values())

    assert await goals_db.delete_goal(db_session, user_id=user_id, goal_id=goal_a.id)

    assert not any((await _counts(db_session, user_id, goal_a.id)).values())
    assert await _counts(db_session, user_id, goal_b.id) == before_b
    assert await _counts(db_session, other_user, goal_o.id) == before_o
    runs_a = await pipeline_run_db.list_runs(
        db_session, user_id=user_id, goal_id=goal_a.id, kind="company_match", limit=10
    )
    assert runs_a == []
    assert await pipeline_run_db.get_latest_run(
        db_session, user_id=user_id, goal_id=goal_b.id, kind="company_match"
    )


async def test_one_failing_run_leaves_another_goals_run_alone(db_session):
    user_id = await make_user(db_session, "iso4@example.com")
    goal_a = await _goal(db_session, user_id, "A")
    goal_b = await _goal(db_session, user_id, "B")
    run_a = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user_id, goal_id=goal_a.id, kind="company_match"
    )
    run_b = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user_id, goal_id=goal_b.id, kind="company_match"
    )

    await pipeline_run_db.mark_finished(
        db_session, run_id=run_a.id, status="failed", error="x", error_code="boom"
    )

    await db_session.refresh(run_b)
    await db_session.refresh(goal_b)
    assert (run_b.status, run_b.error_code, goal_b.status) == ("pending", None, "active")


def test_every_goal_scoped_table_names_its_user_and_goal():
    for model in GOAL_TABLES:
        table = model.__table__
        assert not table.c.user_id.nullable, table.name
        assert not table.c.goal_id.nullable, table.name
        [fk] = list(table.c.goal_id.foreign_keys)
        assert fk.column.table.name == "goals" and fk.ondelete == "CASCADE", table.name
    assert Base.metadata.tables["pipeline_runs"].c.goal_id.foreign_keys


@pytest.mark.parametrize("model", GOAL_TABLES)
def test_no_goal_scoped_table_is_keyed_on_the_user_alone(model):
    for constraint in model.__table__.constraints:
        columns = {c.name for c in getattr(constraint, "columns", [])}
        if columns and constraint.__class__.__name__ == "UniqueConstraint" and "user_id" in columns:
            assert "goal_id" in columns, constraint.name
