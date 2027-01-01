"""Every read page of the admin panel against the real schema, and who may open it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update

from app.admin_panel import health
from app.admin_panel.models import AdminExport
from app.admin_panel.routes import router
from app.core import admin_auth
from app.core.admin_auth import AdminActor, require_admin, require_admin_write
from app.core.security import hash_opaque_token
from app.db.session import get_db
from app.main import app as main_app
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser
from app.models.goal import Goal
from app.models.outreach_draft import OutreachDraft
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from tests.goal_helpers import goal_id_for
from tests.test_agent_sending import _contact
from tests.test_contacts import _owner

BASE = "/admin/panel"
USER_TABS = (
    "onboarding",
    "goals",
    "companies",
    "people",
    "today",
    "messages",
    "connections",
    "learning",
    "notifications",
    "audit",
)
CASE = {"reason": "support_request", "case_reference": "CASE-1"}


class NoRedis:
    def __getattr__(self, name: str) -> Any:
        raise ConnectionError("no redis in this test")


@pytest.fixture
async def panel(db_session, monkeypatch):
    """Calls a panel route as a staff member with the given role."""
    monkeypatch.setattr(health, "get_arq_pool", NoRedis)

    async def not_recorded(*args: Any) -> None:
        return None

    monkeypatch.setattr(admin_auth, "_record_denied", not_recorded)
    app = FastAPI(exception_handlers=main_app.exception_handlers)
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db_session
    staff: dict[str, AdminUser] = {}

    async def send(method: str, path: str, *, role: str = "owner", **kwargs: Any) -> httpx.Response:
        if role not in staff:
            email = f"{role}-{uuid4().hex[:6]}@example.test"
            staff[role] = AdminUser(email=email, name="Staff", role=role)
            db_session.add(staff[role])
            await db_session.commit()
        else:
            # One session serves every call here, so a rollback in one expires the others' staff.
            await db_session.refresh(staff[role])
        actor = AdminActor(
            user=staff[role],
            session_id=uuid4(),
            session_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        app.dependency_overrides[require_admin] = lambda: actor
        app.dependency_overrides[require_admin_write] = lambda: actor
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, BASE + path, **kwargs)

    return send


async def _account(db) -> dict[str, Any]:
    now = datetime.now(UTC)
    user_id = await _owner(db, f"{uuid4().hex[:8]}@example.com")
    goal_id = await goal_id_for(db, user_id)
    person_id = await _contact(db, user_id, "acme.com")
    run = PipelineRun(
        user_id=user_id,
        goal_id=goal_id,
        kind="company_match",
        status="failed",
        error="It stopped.",
        error_code="run_expired",
        started_at=now,
        finished_at=now,
    )
    db.add(run)
    await db.flush()
    draft = OutreachDraft(
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        channel="email",
        sequence_index=0,
        subject="Hi",
        body="private body",
    )
    db.add_all([draft, PipelineStep(pipeline_run_id=run.id, step_name="find", status="failed")])
    await db.flush()
    return {"user": user_id, "goal": goal_id, "run": run.id, "draft": draft.id}


@pytest.mark.parametrize("journey", ["job_seeker", "founder", "meet_people"])
async def test_every_read_page_answers_from_the_real_tables(panel, db_session, journey):
    ids = await _account(db_session)
    # Each journey has its own diagnostics, which read its own tables.
    await db_session.execute(update(Goal).where(Goal.id == ids["goal"]).values(journey=journey))
    user = f"/users/{ids['user']}"
    pages = [
        "/overview",
        f"/overview?days=7&journey={journey}",
        "/health",
        "/users",
        f"/users?q={ids['user']}",
        user,
        *(f"{user}/{tab}" for tab in USER_TABS),
        f"{user}/companies?goal_id={ids['goal']}",
        f"{user}/goals/{ids['goal']}/diagnostics",
        f"{user}/outreach/{ids['draft']}/decisions",
        "/runs?days=30",
        f"/runs/{ids['run']}",
        f"/runs/{ids['run']}/evidence",
        "/failures",
        "/jobs",
        "/outreach",
        "/companies",
        "/companies/acme.com",
        "/sources",
        "/ai-usage",
        "/audit",
        "/staff",
        "/explore?q=50%25",
    ]
    for page in pages:
        response = await panel("GET", page)
        assert response.status_code == 200, (page, response.text)
        assert "private body" not in response.text


async def test_a_nested_id_of_another_account_is_not_found(panel, db_session):
    mine, other = await _account(db_session), await _account(db_session)
    for path in (
        f"/users/{mine['user']}/goals/{other['goal']}/diagnostics",
        f"/users/{mine['user']}/outreach/{other['draft']}/decisions",
    ):
        assert (await panel("GET", path)).status_code == 404


async def test_roles_below_the_permission_are_refused(panel, db_session):
    user = f"/users/{(await _account(db_session))['user']}"
    for role, method, path in (
        ("viewer", "GET", "/users"),
        ("viewer", "GET", "/runs"),
        ("viewer", "POST", f"{user}/reveal"),
        ("support", "POST", f"{user}/disable"),
        ("support", "POST", f"{user}/export"),
        ("operator", "POST", f"{user}/mark-verified"),
        ("operator", "GET", "/staff"),
    ):
        response = await panel(method, path, role=role, json=CASE if method == "POST" else None)
        assert response.status_code == 403, (role, path)


async def test_disable_and_enable_are_audited_with_their_reason(panel, db_session):
    user_id = (await _account(db_session))["user"]
    for action in ("disable", "enable"):
        assert (await panel("POST", f"/users/{user_id}/{action}", json=CASE)).status_code == 200
        event = await db_session.scalar(
            select(AdminAuditEvent).where(AdminAuditEvent.action == f"users.{action}")
        )
        assert (event.target_user_id, event.reason) == (user_id, "support_request")
        assert event.details["case_reference"] == "CASE-1"


async def test_an_export_opens_once_and_only_for_its_maker(panel, db_session):
    user_id = (await _account(db_session))["user"]
    made = await panel("POST", f"/users/{user_id}/export", role="operator", json=CASE)
    body = {"download_token": made.json()["download_token"]}

    assert (await panel("POST", "/exports/redeem", json=body)).status_code == 403
    refused = await db_session.scalar(
        select(AdminAuditEvent).where(
            AdminAuditEvent.action == "users.export_redeem", AdminAuditEvent.outcome == "refused"
        )
    )
    assert refused is not None

    opened = await panel("POST", "/exports/redeem", role="operator", json=body)
    assert opened.status_code == 200
    assert "private body" not in opened.text
    assert (await panel("POST", "/exports/redeem", role="operator", json=body)).status_code == 410
    stored = await db_session.scalar(select(AdminExport))
    assert stored.token_hash == hash_opaque_token(body["download_token"])


async def test_the_audit_trail_filters_by_request_id(panel, db_session):
    await panel("GET", "/failures")
    wanted = AdminAuditEvent(action="users.view", outcome="refused", request_id="req-1")
    db_session.add(wanted)
    await db_session.flush()
    page = (await panel("GET", "/audit?request_id=req-1")).json()
    assert [row["id"] for row in page["items"]] == [str(wanted.id)]


def test_every_panel_write_has_the_write_rate_limit():
    writes = [r for r in router.routes if r.methods - {"GET", "HEAD"}]
    unlimited = [
        r.path
        for r in writes
        if require_admin_write not in [d.call for d in r.dependant.dependencies]
    ]
    # Reveal is a read that happens to be a POST.
    assert unlimited == [f"{BASE}/users/{{user_id}}/reveal"]


async def test_taking_an_incident_is_audited_as_its_own_action(panel, db_session, monkeypatch):
    async def taken(service: str, responder: str) -> None:
        return None

    monkeypatch.setattr(health, "set_responder", taken)
    answered = await panel("POST", "/health/incidents/inroad-agents/responder", json=CASE)

    assert answered.status_code == 200
    actions = list(await db_session.scalars(select(AdminAuditEvent.action)))
    assert actions == ["health.responder"]
