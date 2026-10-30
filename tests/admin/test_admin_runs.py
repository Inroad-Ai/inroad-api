from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.core.admin_auth import AdminActor
from app.models.admin_user import AdminUser
from app.models.company import Company
from app.models.pipeline_run import PipelineRun
from app.models.research_run import ResearchRun
from app.models.user import User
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
