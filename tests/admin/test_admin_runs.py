from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.admin_audit import AdminAuditAction, AdminReason
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.core.settings import settings
from app.jobs.worker import WorkerSettings
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser
from app.models.company import Company
from app.models.pipeline_run import PipelineRun
from app.models.research_run import ResearchRun
from app.models.user import User
from app.services.admin import run_actions
from app.services.admin import runs as runs_service


def _actor(admin: AdminUser) -> AdminActor:
    return AdminActor(
        user=admin,
        session_id=uuid4(),
        session_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


@pytest.mark.asyncio
async def test_run_reads_merge_pipeline_and_research_without_raw_response(db_session):
    admin = AdminUser(email="viewer@example.test", name="Viewer", role="viewer", status="active")
    user = User(email="person@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    company = Company(user_id=user.id, domain="example.test")
    db_session.add(company)
    await db_session.flush()
    pipeline = PipelineRun(
        user_id=user.id, kind="company_match", status="failed", error="safe error"
    )
    research = ResearchRun(
        company_id=company.id,
        user_id=user.id,
        partial=True,
        from_cache=False,
        elapsed_ms=10,
        raw_response={"secret": "must-not-leak"},
    )
    db_session.add_all((pipeline, research))
    await db_session.flush()

    page = await runs_service.list_runs(
        db_session,
        actor=_actor(admin),
        request_id="request-runs",
        kind=None,
        status=None,
        user_id=None,
        user_email=None,
        created_from=None,
        created_to=None,
        cursor=None,
        limit=25,
    )
    failures = await runs_service.list_failures(
        db_session, actor=_actor(admin), request_id="request-failures", cursor=None, limit=25
    )

    assert {item.source for item in page.items} == {"pipeline", "research"}
    assert len(failures.items) == 2
    assert "must-not-leak" not in page.model_dump_json()


@pytest.mark.asyncio
async def test_run_reads_filter_by_normalized_user_email_without_auditing_email(db_session):
    admin = AdminUser(email="viewer-filter@example.test", name="Viewer", role="viewer")
    matched = User(email="matched@example.test")
    other = User(email="other@example.test")
    db_session.add_all((admin, matched, other))
    await db_session.flush()
    db_session.add_all(
        (
            PipelineRun(user_id=matched.id, kind="company_match", status="completed"),
            PipelineRun(user_id=other.id, kind="company_match", status="completed"),
        )
    )
    await db_session.flush()

    page = await runs_service.list_runs(
        db_session,
        actor=_actor(admin),
        request_id="request-email-filter",
        kind=None,
        status=None,
        user_id=None,
        user_email="  MATCHED@example.test  ",
        created_from=None,
        created_to=None,
        cursor=None,
        limit=25,
    )

    assert [item.user_id for item in page.items] == [matched.id]
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.request_id == "request-email-filter")
    )
    assert event is not None
    assert event.target_user_id == matched.id
    assert "matched@example.test" not in str(event.details).lower()


@pytest.mark.asyncio
async def test_retry_failed_run_creates_linked_run_and_enqueues_existing_job(
    db_session, monkeypatch
):
    admin = AdminUser(email="operator-retry@example.test", name="Operator", role="operator")
    user = User(email="retry-user@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    original = PipelineRun(user_id=user.id, kind="company_match", status="failed")
    db_session.add(original)
    await db_session.flush()

    class Pool:
        calls: list[tuple[tuple, dict]] = []

        async def enqueue_job(self, *args, **kwargs):
            self.calls.append((args, kwargs))

    pool = Pool()

    async def notified(_: str) -> None:
        return None

    monkeypatch.setattr(run_actions, "get_arq_pool", lambda: pool)
    monkeypatch.setattr(run_actions, "notify", notified)
    retry = await run_actions.retry_run(
        db_session,
        actor=_actor(admin),
        run_id=original.id,
        reason=AdminReason.OPERATIONS,
        note=None,
        request_id="request-retry",
    )

    assert retry.id != original.id
    assert retry.status == "pending"
    assert pool.calls == [
        (("match_companies", str(retry.id), str(user.id)), {"_job_id": f"pipeline:{retry.id}"})
    ]
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.action == AdminAuditAction.RUNS_RETRY)
    )
    assert event is not None
    assert event.details == {"retried_from": str(original.id)}


@pytest.mark.asyncio
async def test_retry_refuses_running_run(db_session):
    admin = AdminUser(email="operator-active@example.test", name="Operator", role="operator")
    user = User(email="active-user@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    running = PipelineRun(user_id=user.id, kind="company_match", status="running")
    db_session.add(running)
    await db_session.flush()
    with pytest.raises(AppError, match="cannot be retried"):
        await run_actions.retry_run(
            db_session,
            actor=_actor(admin),
            run_id=running.id,
            reason=AdminReason.OPERATIONS,
            note=None,
            request_id=None,
        )


@pytest.mark.asyncio
async def test_cancel_active_run_requires_exact_email_and_keeps_audit_safe(db_session, monkeypatch):
    admin = AdminUser(email="operator-cancel@example.test", name="Operator", role="operator")
    user = User(email="cancel-user@example.test")
    db_session.add_all((admin, user))
    await db_session.flush()
    run = PipelineRun(user_id=user.id, kind="company_match", status="running")
    db_session.add(run)
    await db_session.flush()
    aborted: list[str] = []

    class FakeJob:
        def __init__(self, job_id: str, _pool: object, _queue_name: str) -> None:
            self.job_id = job_id
            assert _queue_name == settings.arq_queue_name

        async def abort(self, *, timeout: float) -> None:
            assert 0 < timeout <= 5
            aborted.append(self.job_id)

    async def notified(_: str) -> None:
        return None

    monkeypatch.setattr(run_actions, "Job", FakeJob)
    monkeypatch.setattr(run_actions, "get_arq_pool", lambda: object())
    monkeypatch.setattr(run_actions, "notify", notified)
    with pytest.raises(AppError, match="Type the user's email"):
        await run_actions.cancel_run(
            db_session,
            actor=_actor(admin),
            run_id=run.id,
            reason=AdminReason.OPERATIONS,
            note=None,
            confirm="wrong@example.test",
            request_id="request-cancel",
        )

    cancelled = await run_actions.cancel_run(
        db_session,
        actor=_actor(admin),
        run_id=run.id,
        reason=AdminReason.OPERATIONS,
        note="duplicate run",
        confirm=user.email,
        request_id="request-cancel",
    )
    assert cancelled.status == "failed"
    assert cancelled.error_code == "cancelled_by_admin"
    assert aborted == [f"pipeline:{run.id}"]
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.action == AdminAuditAction.RUNS_CANCEL)
    )
    assert event is not None
    assert user.email not in str(event.details)


def test_the_user_worker_honours_an_admin_abort():
    assert WorkerSettings.allow_abort_jobs is True
