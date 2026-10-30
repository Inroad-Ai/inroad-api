from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser
from app.models.company import Company
from app.models.connection import Connection
from app.models.notification import Notification
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.profile import Profile
from app.models.research_run import ResearchRun
from app.models.user import User
from app.services.admin import stats as stats_service


@pytest.mark.asyncio
async def test_stats_match_fixed_definitions_and_do_not_create_audit_events(db_session):
    now = datetime(2026, 10, 30, 12, tzinfo=UTC)
    admin = AdminUser(email="viewer@example.test", name="Viewer", role="viewer", status="active")
    current_one = User(
        email="current-one@example.test",
        created_at=now - timedelta(days=25),
        email_verified_at=now - timedelta(days=24),
    )
    current_two = User(email="current-two@example.test", created_at=now - timedelta(days=20))
    previous = User(
        email="previous@example.test",
        created_at=now - timedelta(days=50),
        email_verified_at=now - timedelta(days=49),
    )
    db_session.add_all((admin, current_one, current_two, previous))
    await db_session.flush()

    profile = Profile(
        user_id=current_one.id,
        first_name="Current",
        last_name="One",
        email=current_one.email,
        phone="+10000000000",
        resume_parsed_json={"summary": "present"},
        target_roles=[],
        work_preference=[],
        created_at=now - timedelta(days=23),
    )
    company = Company(
        user_id=current_one.id,
        domain="current.example.test",
        created_at=now - timedelta(days=22),
    )
    previous_company = Company(
        user_id=previous.id,
        domain="previous.example.test",
        created_at=now - timedelta(days=49),
    )
    db_session.add_all((profile, company, previous_company))
    await db_session.flush()

    person = Person(
        user_id=current_one.id,
        company_id=company.id,
        name="Current Person",
        role_category="employee",
        dedup_key="current-person",
    )
    db_session.add(person)
    await db_session.flush()
    db_session.add_all(
        (
            ResearchRun(
                company_id=company.id,
                user_id=current_one.id,
                raw_response={},
                partial=False,
                from_cache=False,
                elapsed_ms=100,
                created_at=now - timedelta(days=2),
            ),
            ResearchRun(
                company_id=company.id,
                user_id=current_one.id,
                raw_response={},
                partial=True,
                from_cache=True,
                elapsed_ms=300,
                created_at=now - timedelta(days=1),
            ),
            ResearchRun(
                company_id=previous_company.id,
                user_id=previous.id,
                raw_response={},
                partial=False,
                from_cache=False,
                elapsed_ms=50,
                created_at=now - timedelta(days=35),
            ),
            PipelineRun(
                user_id=current_one.id,
                kind="company_match",
                status="completed",
                finished_at=now - timedelta(days=4),
            ),
            PipelineRun(
                user_id=current_one.id,
                kind="outreach_draft",
                status="failed",
                finished_at=now - timedelta(days=3),
            ),
            PipelineRun(
                user_id=previous.id,
                kind="company_match",
                status="completed",
                finished_at=now - timedelta(days=40),
            ),
            OutreachDraft(
                user_id=current_one.id,
                person_id=person.id,
                channel="email",
                sequence_index=0,
                body="Current body",
                sent_at=now - timedelta(days=1),
                created_at=now - timedelta(days=2),
            ),
            Connection(user_id=current_one.id, provider="groq", status="connected"),
            # This is a connection, but not an LLM provider. It must never
            # inflate the BYOK metric.
            Connection(user_id=current_two.id, provider="apollo", status="connected"),
            Notification(
                user_id=current_one.id,
                match_id=uuid4(),
                signal_id=uuid4(),
                domain="current.example.test",
                kind="hiring_fit",
                signal_type="hiring",
                provider="test",
                title="Current alert",
                url="https://current.example.test/alert",
                score=0.9,
                created_at=now - timedelta(days=1),
                opened_at=now - timedelta(hours=12),
            ),
            Notification(
                user_id=previous.id,
                match_id=uuid4(),
                signal_id=uuid4(),
                domain="previous.example.test",
                kind="hiring_fit",
                signal_type="hiring",
                provider="test",
                title="Previous alert",
                url="https://previous.example.test/alert",
                score=0.9,
                created_at=now - timedelta(days=40),
            ),
        )
    )
    await db_session.flush()

    overview = await stats_service.get_overview(
        db_session,
        range_="30d",
        now=now,
    )
    expected_metrics = {
        "signups": (2, 1, 100),
        "verified_signups": (1, 1, 0),
        "activated_users": (1, 0, None),
        "researching_users": (1, 1, 0),
        # This is deliberately the immediately preceding seven days, not a
        # seven-day window at the beginning of the selected thirty-day range.
        "active_users_7d": (1, 0, None),
        "research_runs": (2, 1, 100),
        "research_runs_from_cache": (1, 0, None),
        "research_runs_partial": (1, 0, None),
        "research_latency_p50_ms": (100, 50, 100),
        "research_latency_p95_ms": (100, 50, 100),
        "pipeline_success_rate": (50, 100, -50),
        "outreach_drafts": (1, 0, None),
        "outreach_sent": (1, 0, None),
        "saved_companies": (1, 1, 0),
        "byok_users": (1, 1, 0),
        "alerts_delivered": (1, 1, 0),
        "alerts_opened": (1, 0, None),
    }
    for name, (value, previous_value, delta_percent) in expected_metrics.items():
        metric = getattr(overview, name)
        assert (metric.value, metric.previous_value, metric.delta_percent) == (
            value,
            previous_value,
            delta_percent,
        )

    signups = await stats_service.get_timeseries(
        db_session,
        metric="signups",
        range_="30d",
        bucket="day",
        now=now,
    )
    assert len(signups.points) == 31
    signups_by_day = {
        point.bucket_start.date().isoformat(): point.value for point in signups.points
    }
    assert signups_by_day["2026-10-05"] == 1
    assert signups_by_day["2026-10-06"] == 0
    assert signups_by_day["2026-10-10"] == 1

    research = await stats_service.get_timeseries(
        db_session,
        metric="research_runs",
        range_="30d",
        bucket="day",
        now=now,
    )
    assert len(research.points) == 31
    assert sum(point.value or 0 for point in research.points) == 2
    assert sum(point.from_cache or 0 for point in research.points) == 1
    assert sum(point.partial or 0 for point in research.points) == 1
    # The four series are mutually exclusive, so the rendered stacked total
    # can never exceed the API's total run count.
    assert all(
        (point.fresh_complete or 0)
        + (point.fresh_partial or 0)
        + (point.cached_complete or 0)
        + (point.cached_partial or 0)
        == (point.value or 0)
        for point in research.points
    )

    outcomes = await stats_service.get_timeseries(
        db_session,
        metric="pipeline_outcomes",
        range_="30d",
        bucket="week",
        now=now,
    )
    assert len(outcomes.points) == 5
    assert sum(point.completed or 0 for point in outcomes.points) == 1
    assert sum(point.failed or 0 for point in outcomes.points) == 1

    weekly_ninety_days = await stats_service.get_timeseries(
        db_session,
        metric="signups",
        range_="90d",
        bucket="week",
        now=now,
    )
    assert len(weekly_ninety_days.points) == 14

    funnel = await stats_service.get_funnel(
        db_session,
        range_="30d",
        now=now,
    )
    assert [(step.key, step.users) for step in funnel.steps] == [
        ("signups", 2),
        ("verified", 1),
        ("activated", 1),
        ("researched", 1),
        ("saved_company", 1),
        ("outreach_sent", 1),
    ]
    assert funnel.steps[-1].conversion_rate == 50

    assert list((await db_session.scalars(select(AdminAuditEvent))).all()) == []


@pytest.mark.asyncio
async def test_stats_empty_range_is_zero_and_uses_no_division_by_zero(db_session):
    now = datetime(2026, 10, 30, 12, tzinfo=UTC)
    admin = AdminUser(email="viewer@example.test", name="Viewer", role="viewer", status="active")
    db_session.add(admin)
    await db_session.flush()

    overview = await stats_service.get_overview(
        db_session,
        range_="7d",
        now=now,
    )
    assert overview.signups.value == 0
    assert overview.signups.delta_percent is None
    assert overview.pipeline_success_rate.value == 0
    assert overview.pipeline_success_rate.delta_percent is None

    funnel = await stats_service.get_funnel(
        db_session,
        range_="7d",
        now=now,
    )
    assert all(step.users == 0 and step.conversion_rate is None for step in funnel.steps)


@pytest.mark.asyncio
async def test_timeseries_is_utc_zero_filled_and_uses_half_open_range_boundaries(db_session):
    now = datetime(2026, 10, 30, 12, tzinfo=UTC)
    start_at = now - timedelta(days=7)
    db_session.add_all(
        (
            User(email="included@example.test", created_at=start_at),
            User(email="excluded@example.test", created_at=now),
        )
    )
    await db_session.flush()
    await db_session.execute(text("SET LOCAL TIME ZONE 'Asia/Karachi'"))

    admin = AdminUser(email="viewer@example.test", name="Viewer", role="viewer", status="active")
    db_session.add(admin)
    await db_session.flush()
    series = await stats_service.get_timeseries(
        db_session,
        metric="signups",
        range_="7d",
        bucket="day",
        now=now,
    )

    assert len(series.points) == 8
    assert all(point.bucket_start.utcoffset() == timedelta(0) for point in series.points)
    values = {point.bucket_start.date().isoformat(): point.value for point in series.points}
    assert values["2026-10-23"] == 1
    assert values["2026-10-30"] == 0
    assert sum(value or 0 for value in values.values()) == 1
