from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.admin_panel import runs, scheduled
from app.admin_panel.schemas import PeerState
from app.jobs.scheduled import Schedule, ScheduledJob, ScheduledJobsOut, ScheduledRun
from tests.admin.test_admin_panel_routes import panel as panel

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


def worker() -> ScheduledJobsOut:
    return ScheduledJobsOut(
        service="inroad-api",
        queue="test",
        checked_at=NOW,
        published_at=NOW,
        history_started_at=NOW - timedelta(hours=1),
        worker_heartbeat=True,
    )


def job(**changes) -> ScheduledJob:
    values = dict(
        key="cron:find",
        function="find",
        label="Find work",
        description="Find waiting work.",
        registered=True,
        enabled=True,
        schedule=Schedule(minute=None),
        run_at_startup=False,
        timeout_seconds=50,
        history_available=True,
    )
    values.update(changes)
    return ScheduledJob(**values)


def run(status="succeeded", *, started_at=NOW) -> ScheduledRun:
    return ScheduledRun(id="a", status=status, started_at=started_at)


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"registered": False}, "not_running_here"),
        ({"enabled": False}, "off"),
        ({"history_available": False}, "no_data"),
        ({"last_run": run("running")}, "running"),
        ({"last_run": run("failed")}, "failed"),
        ({"last_run": run()}, "ok"),
    ],
)
def test_every_status(changes, expected):
    assert scheduled.project(job(**changes), worker(), NOW).status == expected


def test_late_starts_strictly_after_expected_tick_plus_grace():
    item = job(last_run=run(started_at=NOW))
    expected = item.schedule.next(NOW)
    boundary = expected + timedelta(seconds=180)
    assert scheduled.project(item, worker(), boundary).status == "ok"
    result = scheduled.project(item, worker(), boundary + timedelta(microseconds=1))
    assert result.status == "late" and result.expected_run_at == expected


def test_fresh_install_is_not_late_before_its_first_expected_tick():
    current = worker().model_copy(update={"history_started_at": NOW})
    assert scheduled.project(job(), current, NOW).status == "ok"


def test_missing_heartbeat_does_not_invent_zero_counts():
    current = worker().model_copy(update={"worker_heartbeat": False})
    result = scheduled.project(job(last_run=run()), current, NOW)
    assert result.status == "no_data" and result.counts_24h is None


@pytest.mark.parametrize(
    "schedule,expected",
    [
        (Schedule(), datetime(2027, 1, 2, 12, 1, 0, 123456, tzinfo=UTC)),
        (Schedule(minute=15), datetime(2027, 1, 2, 12, 15, 0, 123456, tzinfo=UTC)),
        (Schedule(hour=5, minute=0), datetime(2027, 1, 3, 5, 0, 0, 123456, tzinfo=UTC)),
        (
            Schedule(weekday="mon", hour=5, minute=0),
            datetime(2027, 1, 4, 5, 0, 0, 123456, tzinfo=UTC),
        ),
        (Schedule(day=1, hour=5, minute=0), datetime(2027, 2, 1, 5, 0, 0, 123456, tzinfo=UTC)),
    ],
)
def test_next_run_uses_arq_in_utc(schedule, expected):
    assert schedule.next(NOW) == expected


async def test_unavailable_peer_has_a_visible_state_without_fake_jobs(monkeypatch):
    async def read(service):
        if service == "inroad-api":
            return worker().model_copy(update={"jobs": [job(last_run=run())]}), scheduled.PeerState(
                service=service, state="ok", checked_at=NOW
            )
        return None, scheduled.PeerState(service=service, state="unavailable", checked_at=NOW)

    monkeypatch.setattr(scheduled, "_worker", read)
    result = await scheduled.overview()
    assert len(result.jobs) == 1 and len(result.peers) == 4
    assert [state.state for state in result.peers].count("unavailable") == 3


async def test_worker_schema_rejects_a_service_mismatch(monkeypatch):
    async def call(*args, **kwargs):
        return worker().model_dump(mode="json"), scheduled.PeerState(
            service="inroad-sourcing", state="ok", checked_at=NOW
        )

    monkeypatch.setattr(scheduled.peers, "call", call)
    result, state = await scheduled._worker("inroad-sourcing")
    assert result is None and state.state == "unavailable"


async def test_endpoint_requires_runs_permission_and_audits_success(panel, monkeypatch, db_session):
    from sqlalchemy import select

    from app.models.admin_audit_event import AdminAuditEvent

    async def overview(db=None):
        return scheduled.ScheduledJobsResponse(checked_at=NOW, jobs=[], peers=[])

    monkeypatch.setattr(scheduled, "overview", overview)
    assert (await panel("GET", "/scheduled-jobs", role="viewer")).status_code == 403
    response = await panel("GET", "/scheduled-jobs", role="owner")
    assert response.status_code == 200
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.action == "runs.view")
    )
    assert event is not None and event.details["page"] == "scheduled_jobs"


async def test_cached_peer_inventory_becomes_no_data_during_an_outage(monkeypatch):
    saved = worker().model_copy(
        update={"service": "inroad-sourcing", "jobs": [job(last_run=run())]}
    )

    async def read(service):
        return None, scheduled.PeerState(service=service, state="unavailable", checked_at=NOW)

    async def snapshot(service, value=None):
        return saved if service == "inroad-sourcing" else None

    monkeypatch.setattr(scheduled, "_worker", read)
    monkeypatch.setattr(scheduled, "_snapshot", snapshot)
    result = await scheduled.overview()
    assert len(result.jobs) == 1
    row = result.jobs[0]
    assert row.status == "no_data" and row.counts_24h is None
    assert row.next_run_at is None and row.daily_outcomes == []


def test_api_catalog_covers_every_registered_cron_with_plain_metadata():
    from app.jobs.worker import WorkerSettings

    catalog = WorkerSettings.schedule_catalog
    assert len(catalog) == 11
    assert WorkerSettings.health_check_interval == 60
    assert {entry.key for entry in catalog} == {cron.name for cron in WorkerSettings.cron_jobs}
    assert all(entry.label.strip() and entry.description.strip() for entry in catalog)
    assert all(cron.job_id is None and cron.unique for cron in WorkerSettings.cron_jobs)


async def test_api_uses_existing_job_runs_and_only_safe_metadata(db_session):
    from app.admin_panel.models import JobRun

    current = worker().model_copy(update={"jobs": [job()]})
    records = [
        JobRun(
            service="inroad-api",
            function="cron:find",
            job_id=f"j{i}",
            is_cron=True,
            status="succeeded",
            started_at=NOW - timedelta(minutes=i + 1),
            finished_at=NOW - timedelta(minutes=i + 1) + timedelta(seconds=1),
            summary={"queued": 3, "private_person_name": "Private", "arbitrary_id": 123},
        )
        for i in range(55)
    ]
    records.extend(
        [
            JobRun(
                service="inroad-api",
                function="cron:find",
                job_id="failed",
                is_cron=True,
                status="failed",
                started_at=NOW - timedelta(seconds=20),
                finished_at=NOW - timedelta(seconds=19),
                error="ValueError: email secret@example.test",
            ),
            JobRun(
                service="inroad-api",
                function="cron:find",
                job_id="skipped",
                is_cron=True,
                status="succeeded",
                started_at=NOW - timedelta(seconds=10),
                summary={"scheduled_skipped": True},
            ),
        ]
    )
    db_session.add_all(records)
    await db_session.flush()
    await scheduled.api_history(db_session, current, NOW)
    item = current.jobs[0]
    assert item.counts_24h.succeeded == 55 and item.counts_24h.failed == 1
    assert len(item.recent_runs) == 50
    assert item.last_run.error_code == "ValueError"
    assert item.last_success_at is not None
    assert item.history_started_at == NOW - timedelta(minutes=55)
    body = item.model_dump_json()
    assert "secret@example.test" not in body and "Private" not in body
    assert "arbitrary_id" not in body
    assert item.recent_runs[-1].counts == {"queued": 3}
    assert sum(day.succeeded for day in item.daily_outcomes) == 55


async def test_api_projects_abandoned_running_attempt_without_changing_it(db_session):
    from app.admin_panel.models import JobRun

    current = worker().model_copy(update={"jobs": [job()]})
    abandoned = JobRun(
        service="inroad-api",
        function="cron:find",
        job_id="crashed",
        is_cron=True,
        status="running",
        started_at=NOW - timedelta(minutes=5),
    )
    db_session.add(abandoned)
    await db_session.flush()
    await scheduled.api_history(db_session, current, NOW)
    item = current.jobs[0]
    assert item.last_run.status == "interrupted"
    assert item.counts_24h.interrupted == 1 and item.counts_24h.running == 0
    assert abandoned.status == "running" and abandoned.finished_at is None


async def test_normal_history_is_filtered_before_its_page_limit(db_session, monkeypatch):
    from app.admin_panel import runs
    from app.admin_panel.models import JobRun

    db_session.add(
        JobRun(
            service="inroad-api",
            function="on_demand",
            job_id="plain",
            started_at=NOW - timedelta(hours=1),
            is_cron=False,
            status="succeeded",
        )
    )
    db_session.add_all(
        JobRun(
            service="inroad-api",
            function="cron:find",
            job_id=f"tick{i}",
            started_at=NOW - timedelta(seconds=i),
            is_cron=True,
            status="succeeded",
        )
        for i in range(5)
    )
    await db_session.flush()

    async def call(service, *args, **kwargs):
        return {}, scheduled.PeerState(service=service, state="ok", checked_at=NOW)

    monkeypatch.setattr(runs.peers, "call", call)
    result = await runs.jobs(db_session, days=7, function=None, status=None, limit=1, is_cron=False)
    assert len(result.recent) == 1 and result.recent[0].function == "on_demand"
    assert all(not row.is_cron for row in result.jobs)


async def test_agent_schedule_read_uses_its_existing_observability_scope(monkeypatch):
    seen = []

    async def call(service, method, path, **kwargs):
        seen.append(kwargs["scope"])
        return worker().model_copy(update={"service": service}).model_dump(
            mode="json"
        ), scheduled.PeerState(service=service, state="ok", checked_at=NOW)

    monkeypatch.setattr(scheduled.peers, "call", call)
    result, state = await scheduled._worker("inroad-agents")
    assert result is not None and state.state == "ok"
    assert seen == ["observability:read"]


async def test_logical_skips_are_distinct_from_success_in_api_history(db_session):
    from app.admin_panel.models import JobRun

    current = worker().model_copy(update={"jobs": [job()]})
    db_session.add(
        JobRun(
            service="inroad-api",
            function="cron:find",
            job_id="not-configured",
            is_cron=True,
            status="succeeded",
            started_at=NOW - timedelta(seconds=5),
            finished_at=NOW,
            summary={"scheduled_outcome": "skipped"},
        )
    )
    await db_session.flush()
    await scheduled.api_history(db_session, current, NOW)
    item = current.jobs[0]
    assert item.last_run.status == "skipped"
    assert item.last_success_at is None
    assert item.counts_24h.succeeded == 0 and item.counts_24h.skipped == 1
    assert item.daily_outcomes[0].skipped == 1


@pytest.mark.parametrize(
    ("is_cron", "sent"), [(None, {"days": 7}), (False, {"days": 7, "is_cron": False})]
)
async def test_other_services_get_the_filter_only_when_it_is_set(
    db_session, monkeypatch, is_cron, sent
):
    asked = []

    async def call(service, method, path, *, params=None, **_):
        asked.append(params)
        return None, PeerState(service=service, state="unavailable", checked_at=NOW)

    monkeypatch.setattr(runs.peers, "call", call)
    await runs.jobs(db_session, days=7, function=None, status=None, limit=5, is_cron=is_cron)
    assert asked == [sent, sent]
