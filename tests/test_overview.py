from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models.company import Company
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.schemas.company import CompanySort
from app.services import companies as companies_service
from app.services import overview as overview_service
from app.services import people_records as people_service
from tests.helpers import make_user


async def test_actions_ignore_old_closed_rows_and_other_users(db_session):
    owner = await make_user(db_session, "actions@overview.test")
    other = await make_user(db_session, "other@overview.test")
    old = datetime.now(UTC) - timedelta(days=9)

    for index in range(30):
        db_session.add(
            Company(user_id=owner, domain=f"closed-{index}.test", stage="closed", updated_at=old)
        )
    follow_up = Company(user_id=owner, domain="follow-up.test", stage="contacted", updated_at=old)
    db_session.add(follow_up)
    db_session.add(Company(user_id=other, domain="private.test", stage="contacted", updated_at=old))
    await db_session.flush()

    actions = await overview_service.get_actions(db_session, user_id=owner)

    assert actions.follow_up_companies_total == 1
    assert [row.domain for row in actions.follow_up_companies] == ["follow-up.test"]


async def test_actions_distinguish_latest_matches_people_and_uncontacted(db_session):
    owner = await make_user(db_session, "categories@overview.test")
    other = await make_user(db_session, "categories-other@overview.test")
    now = datetime.now(UTC)
    old = now - timedelta(days=7)
    matched = Company(user_id=owner, domain="matched.test", stage="researched")
    stale_match = Company(user_id=owner, domain="stale-match.test", stage="researched")
    untouched = Company(user_id=owner, domain="untouched.test", stage="researched")
    followup_company = Company(user_id=owner, domain="followup-person.test", stage="contacted")
    db_session.add_all([matched, stale_match, untouched, followup_company])
    await db_session.flush()

    contact = Person(
        user_id=owner,
        company_id=untouched.id,
        name="Contact",
        role_category="recruiter",
        dedup_key="contact",
        stage="found",
    )
    overdue = Person(
        user_id=owner,
        company_id=followup_company.id,
        name="Overdue",
        role_category="recruiter",
        dedup_key="overdue",
        stage="contacted",
        contacted_at=old,
    )
    replied = Person(
        user_id=owner,
        company_id=matched.id,
        name="Replied",
        role_category="employee",
        dedup_key="replied",
        stage="replied",
        contacted_at=old,
    )
    db_session.add_all([contact, overdue, replied])
    await db_session.flush()
    untouched.primary_contact_id = contact.id

    previous_run = PipelineRun(
        user_id=owner, kind="company_match", status="completed", finished_at=old
    )
    latest_run = PipelineRun(
        user_id=owner, kind="company_match", status="completed", finished_at=now
    )
    db_session.add_all([previous_run, latest_run])
    await db_session.flush()
    db_session.add_all(
        [
            PipelineStep(
                pipeline_run_id=previous_run.id,
                step_name="save_matches",
                status="succeeded",
                output={"saved_company_ids": [str(stale_match.id)]},
            ),
            PipelineStep(
                pipeline_run_id=latest_run.id,
                step_name="save_matches",
                status="succeeded",
                output={"saved_company_ids": [str(matched.id)]},
            ),
        ]
    )
    db_session.add(Company(user_id=other, domain="other-match.test", stage="researched"))
    await db_session.flush()

    actions = await overview_service.get_actions(db_session, user_id=owner)
    people = await people_service.get_overview(db_session, user_id=owner)

    assert [row.domain for row in actions.new_matches] == ["matched.test"]
    assert [row.domain for row in actions.never_contacted] == ["untouched.test"]
    assert [row.name for row in actions.follow_up_people] == ["Overdue"]
    assert [row.name for row in actions.replies] == ["Replied"]
    assert people.contacted_people == 2
    assert people.by_stage["replied"] == 1


async def test_filtered_company_list_keeps_exact_total(db_session):
    owner = await make_user(db_session, "filters@overview.test")
    cutoff = datetime.now(UTC) - timedelta(days=5)
    old = cutoff - timedelta(days=1)
    db_session.add_all(
        [
            Company(user_id=owner, domain="overdue.test", stage="contacted", updated_at=old),
            Company(user_id=owner, domain="new.test", stage="contacted"),
            Company(user_id=owner, domain="closed.test", stage="closed", updated_at=old),
        ]
    )
    await db_session.flush()

    result = await companies_service.list_companies(
        db_session,
        user_id=owner,
        search=None,
        stage="contacted",
        sort=CompanySort.updated_asc,
        page=1,
        page_size=5,
        updated_before=cutoff,
    )

    assert result.total == 1
    assert [row.domain for row in result.items] == ["overdue.test"]
