from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from app.admin_agent_observability import service
from app.admin_agent_observability.access import has_access, require_agent_runs_access
from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser
from app.models.profile import Profile
from app.models.user import User

_USER_ID = "5b0f1f5e-27c8-4c8d-9b0e-3d1c1f7a9a10"
_RUN = {
    "id": "a35a9896-c174-4808-94d8-71bb8fd0e279",
    "kind": "concierge_turn",
    "status": "done",
    "error": None,
    "journey": "career_switch",
    "thread_kind": "concierge",
    "thread_id": "thread-1",
    "plan_id": None,
    "turn_id": "turn-1",
    "user_id": _USER_ID,
    "user_name": None,
    "user_email": None,
    "started_at": "2026-12-20T10:00:00Z",
    "ended_at": "2026-12-20T10:00:04Z",
    "latency_ms": 4000,
    "calls": 1,
    "failed_calls": 0,
    "input_tokens": 120,
    "output_tokens": 40,
    "cost_usd": "0.0012",
    "models": [],
    "failed_children": 0,
}


def _actor(admin: AdminUser) -> AdminActor:
    return AdminActor(
        user=admin, session_id=uuid4(), session_expires_at=datetime.now(UTC) + timedelta(hours=1)
    )


def _peer(monkeypatch: pytest.MonkeyPatch, status: int, body: Any, seen: dict[str, Any]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["query"] = dict(request.url.params)
        return httpx.Response(status, json=body)

    async def signer(*, audience: str, scope: str) -> str:
        seen["audience"], seen["scope"] = audience, scope
        return "token"

    original = service.AdminPeerClient

    def client(**kwargs: Any) -> Any:
        return original(**kwargs, transport=httpx.MockTransport(handler), signer=signer)

    monkeypatch.setattr(service.settings, "agents_base_url", "http://agents")
    monkeypatch.setattr(service, "AdminPeerClient", client)


async def _maya(db_session: Any) -> None:
    db_session.add(User(id=UUID(_USER_ID), email="maya@example.com"))
    await db_session.flush()
    profile = Profile(first_name="Maya", last_name="Example", email="maya@example.com", phone="")
    profile.user_id = UUID(_USER_ID)
    db_session.add(profile)
    await db_session.flush()


async def _admin(db_session: Any, role: str = "support") -> AdminUser:
    admin = AdminUser(email=f"{role}-{uuid4().hex[:6]}@example.test", name="Admin", role=role)
    db_session.add(admin)
    await db_session.flush()
    return admin


def test_full_content_needs_more_than_a_viewer_role() -> None:
    assert not has_access("viewer")
    assert has_access("support")
    assert has_access("owner")
    assert not has_access("unknown")


@pytest.mark.asyncio
async def test_viewer_is_refused_and_support_is_allowed(db_session):
    viewer = await _admin(db_session, "viewer")
    support = await _admin(db_session, "support")

    with pytest.raises(AppError) as error:
        await require_agent_runs_access(_actor(viewer))
    assert error.value.status_code == 403
    assert (await require_agent_runs_access(_actor(support))).user is support


@pytest.mark.asyncio
async def test_runs_are_read_with_the_observability_scope_and_audited(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    _peer(monkeypatch, 200, {"items": [_RUN], "next_cursor": None}, seen)
    await _maya(db_session)
    admin = await _admin(db_session)

    page = await service.list_runs(
        db_session,
        actor=_actor(admin),
        request_id="req-1",
        params={"journey": "career_switch", "status": None, "limit": 25},
    )

    assert page.items[0].user_email == "maya@example.com"
    assert seen["audience"] == "inroad-agents"
    assert seen["scope"] == "observability:read"
    assert seen["path"] == "/v1/observability/runs"
    assert seen["query"] == {"journey": "career_switch", "limit": "25"}
    events = (
        await db_session.scalars(
            select(AdminAuditEvent).where(AdminAuditEvent.admin_user_id == admin.id)
        )
    ).all()
    assert [(e.action, e.details["operation"]) for e in events] == [
        (AdminAuditAction.RUNS_VIEW.value, "agent_runs.list_runs")
    ]


@pytest.mark.asyncio
async def test_run_view_audits_the_run_and_its_owner(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    tree = {"run": _RUN, "input": {"message": "hi"}, "output": None, "calls": [], "steps": []}
    _peer(monkeypatch, 200, tree, seen)
    admin = await _admin(db_session)

    result = await service.run_tree(
        db_session, actor=_actor(admin), request_id=None, job_id=uuid4()
    )

    assert result.input == {"message": "hi"}
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.admin_user_id == admin.id)
    )
    assert event is not None
    assert event.target_type == "agent_run"
    assert str(event.target_user_id) == _USER_ID


@pytest.mark.asyncio
async def test_missing_run_is_a_404(db_session, monkeypatch):
    _peer(monkeypatch, 404, {"detail": "Run not found"}, {})
    admin = await _admin(db_session)

    with pytest.raises(AppError) as error:
        await service.run_tree(db_session, actor=_actor(admin), request_id=None, job_id=uuid4())

    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_bad_peer_body_is_refused_without_auditing(db_session, monkeypatch):
    _peer(monkeypatch, 200, {"items": "not a list"}, {})
    admin = await _admin(db_session)

    with pytest.raises(AppError) as error:
        await service.list_runs(db_session, actor=_actor(admin), request_id=None, params={})

    assert error.value.status_code == 502
    count = await db_session.scalar(
        select(AdminAuditEvent.id).where(AdminAuditEvent.admin_user_id == admin.id)
    )
    assert count is None


@pytest.mark.asyncio
async def test_agents_not_configured_is_503(db_session, monkeypatch):
    monkeypatch.setattr(service.settings, "agents_base_url", "")
    admin = await _admin(db_session)

    with pytest.raises(AppError) as error:
        await service.usage(db_session, actor=_actor(admin), request_id=None, params={})

    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_usage_by_job_kind_keeps_call_times(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    row = {
        "key": "chat_turn",
        "calls": 4,
        "failed_calls": 1,
        "input_tokens": 100,
        "output_tokens": 20,
        "cost_usd": None,
        "avg_latency_ms": 900,
        "slowest_latency_ms": 2400,
    }
    _peer(monkeypatch, 200, {"group_by": "kind", "rows": [row]}, seen)
    admin = await _admin(db_session)

    usage = await service.usage(
        db_session, actor=_actor(admin), request_id=None, params={"group_by": "kind"}
    )

    assert seen["query"] == {"group_by": "kind"}
    assert (usage.rows[0].avg_latency_ms, usage.rows[0].slowest_latency_ms) == (900, 2400)


_THREAD = {
    "thread_id": "chat-1",
    "thread_kind": "chat",
    "title": "Find payments companies",
    "goal_id": None,
    "goal_title": None,
    "parent_thread_id": None,
    "turns": 1,
    "failed_turns": 0,
    "last_status": "done",
    "started_at": "2026-12-20T10:00:00Z",
    "last_at": "2026-12-20T10:00:00Z",
}


@pytest.mark.asyncio
async def test_people_are_searched_and_audited(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    person = {
        "user_id": _USER_ID,
        "user_name": None,
        "user_email": None,
        "goals": 1,
        "threads": 2,
        "runs": 3,
        "failed_runs": 0,
        "last_at": "2026-12-20T10:00:00Z",
    }
    stranger = {**person, "user_id": str(uuid4())}
    _peer(monkeypatch, 200, {"items": [stranger, person]}, seen)
    await _maya(db_session)
    admin = await _admin(db_session)

    page = await service.people(
        db_session, actor=_actor(admin), request_id=None, params={"person": "MAYA ex", "limit": 25}
    )

    (found,) = page.items
    assert (found.user_name, found.user_email) == ("Maya Example", "maya@example.com")
    assert (seen["path"], seen["query"]) == (
        "/v1/observability/people",
        {"limit": "5000"},
    )
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.admin_user_id == admin.id)
    )
    assert event is not None and event.details["operation"] == "agent_runs.list_people"


@pytest.mark.asyncio
async def test_threads_are_read_for_one_person(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    _peer(monkeypatch, 200, {"items": [_THREAD]}, seen)
    admin = await _admin(db_session)

    result = await service.threads(
        db_session,
        actor=_actor(admin),
        request_id=None,
        user_id=UUID(_USER_ID),
        params={"goal_id": None, "no_goal": "true"},
    )

    assert result.items[0].title == "Find payments companies"
    assert seen["query"] == {"user_id": _USER_ID, "no_goal": "true"}


@pytest.mark.asyncio
async def test_thread_view_sends_the_owner_and_audits_it(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    turn = {
        "key": "turn-1",
        "started_at": "2026-12-20T10:00:00Z",
        "status": "done",
        "error": None,
        "latency_ms": 900,
        "asked": "Find payments companies",
        "answer": "Here are three.",
        "runs": [
            {
                "job_id": _RUN["id"],
                "kind": "chat_turn",
                "status": "done",
                "error": None,
                "started_at": "2026-12-20T10:00:00Z",
                "latency_ms": 900,
                "calls": [],
                "agents": [
                    {
                        "name": "inroad-sourcing POST /v1/companies/search",
                        "kind": "data_call",
                        "status": "done",
                        "error": None,
                        "latency_ms": 120,
                        "input": {"body": {"query": "payments"}},
                        "output": {"status": 200, "body": {"items": [{"name": "Acme"}]}},
                        "label": "Send companies search",
                        "summary": "1 result",
                    }
                ],
            }
        ],
    }
    body = {
        "user_id": _USER_ID,
        "user_name": None,
        "user_email": None,
        "thread": _THREAD,
        "parent": None,
        "children": [],
        "turns": [turn],
    }
    _peer(monkeypatch, 200, body, seen)
    await _maya(db_session)
    admin = await _admin(db_session)

    detail = await service.thread(
        db_session, actor=_actor(admin), request_id=None, user_id=UUID(_USER_ID), thread_id="chat-1"
    )

    assert (detail.user_name, detail.user_email) == ("Maya Example", "maya@example.com")
    assert detail.turns[0].answer == "Here are three."
    data_call = detail.turns[0].runs[0].agents[0]
    assert (data_call.label, data_call.summary) == ("Send companies search", "1 result")
    assert data_call.output["body"] == {"items": [{"name": "Acme"}]}
    assert (seen["path"], seen["query"]) == (
        "/v1/observability/threads/chat-1",
        {"user_id": _USER_ID},
    )
    event = await db_session.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.admin_user_id == admin.id)
    )
    assert event is not None
    assert (event.target_type, str(event.target_user_id)) == ("agent_thread", _USER_ID)


_EVAL_RUN = {
    "id": "0d6c8f3e-6a51-4c3b-9a49-1b7c4b0a9e21",
    "kind": "intake_bench",
    "label": "Intake benchmark, 3 people",
    "provider": "gemini",
    "model": "gemini-test",
    "status": "done",
    "started_at": "2026-12-20T10:00:00Z",
    "ended_at": "2026-12-20T10:03:00Z",
    "cases": 3,
    "passed": 2,
    "failed": 1,
    "pass_rate": 0.6667,
    "avg_latency_ms": 4000,
    "slowest_latency_ms": 9000,
}
_EVAL_CASE = {
    "case": "thin_job",
    "passed": False,
    "score": "40",
    "reason": "wrong_confident",
    "latency_ms": 9000,
    "expected": {"journey": "job_seeker"},
    "got": {"journey": "founder"},
    "user_id": None,
    "thread_id": None,
    "job_id": "a35a9896-c174-4808-94d8-71bb8fd0e279",
}


async def _operations(db_session: Any, admin: AdminUser) -> list[tuple[str, str | None]]:
    events = (
        await db_session.scalars(
            select(AdminAuditEvent).where(AdminAuditEvent.admin_user_id == admin.id)
        )
    ).all()
    return [(e.details["operation"], e.target_id) for e in events]


@pytest.mark.asyncio
async def test_eval_runs_are_listed_with_the_kind_filter_and_audited(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    _peer(
        monkeypatch,
        200,
        {"items": [_EVAL_RUN], "next_cursor": None, "kinds": ["intake_bench"]},
        seen,
    )
    admin = await _admin(db_session)

    page = await service.eval_runs(
        db_session,
        actor=_actor(admin),
        request_id="req-1",
        params={"kind": "intake_bench", "cursor": None, "limit": 25},
    )

    assert page.items[0].pass_rate == 0.6667
    assert page.kinds == ["intake_bench"]
    assert seen["path"] == "/v1/observability/evals/runs"
    assert seen["query"] == {"kind": "intake_bench", "limit": "25"}
    assert seen["scope"] == "observability:read"
    assert await _operations(db_session, admin) == [("agent_runs.list_eval_runs", None)]


@pytest.mark.asyncio
async def test_one_eval_run_is_read_and_audited(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    _peer(monkeypatch, 200, {"run": _EVAL_RUN, "cases": [_EVAL_CASE]}, seen)
    admin = await _admin(db_session)
    run_id = UUID(_EVAL_RUN["id"])

    detail = await service.eval_run(db_session, actor=_actor(admin), request_id=None, run_id=run_id)

    assert detail.cases[0].job_id == UUID(_EVAL_CASE["job_id"])
    assert seen["path"] == f"/v1/observability/evals/runs/{run_id}"
    assert await _operations(db_session, admin) == [("agent_runs.view_eval_run", str(run_id))]


@pytest.mark.asyncio
async def test_two_eval_runs_are_compared(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    base, target = uuid4(), UUID(_EVAL_RUN["id"])
    body = {
        "base": {**_EVAL_RUN, "id": str(base)},
        "target": _EVAL_RUN,
        "worse": 1,
        "better": 0,
        "same": 0,
        "new": 0,
        "missing": 0,
        "cases": [
            {
                "case": "thin_job",
                "change": "worse",
                "base": {**_EVAL_CASE, "passed": True, "score": "95"},
                "target": _EVAL_CASE,
            }
        ],
    }
    _peer(monkeypatch, 200, body, seen)
    admin = await _admin(db_session)

    result = await service.eval_compare(
        db_session, actor=_actor(admin), request_id=None, base=base, target=target
    )

    assert result.worse == 1 and result.cases[0].change == "worse"
    assert seen["path"] == "/v1/observability/evals/compare"
    assert seen["query"] == {"base": str(base), "target": str(target)}
    assert await _operations(db_session, admin) == [("agent_runs.compare_eval_runs", str(target))]


@pytest.mark.asyncio
async def test_eval_trend_passes_its_window(db_session, monkeypatch):
    seen: dict[str, Any] = {}
    point = {k: _EVAL_RUN[k] for k in ("id", "kind", "model", "started_at", "cases", "passed")}
    _peer(
        monkeypatch,
        200,
        {"points": [{**point, "pass_rate": 0.6667, "avg_latency_ms": 4000}]},
        seen,
    )
    admin = await _admin(db_session)

    trend = await service.eval_trend(
        db_session, actor=_actor(admin), request_id=None, params={"kind": None, "days": 30}
    )

    assert len(trend.points) == 1
    assert seen["query"] == {"days": "30"}
    assert await _operations(db_session, admin) == [("agent_runs.eval_trend", None)]


@pytest.mark.asyncio
async def test_missing_eval_run_is_a_404(db_session, monkeypatch):
    _peer(monkeypatch, 404, {"detail": "Eval run not found"}, {})
    admin = await _admin(db_session)

    with pytest.raises(AppError) as caught:
        await service.eval_run(db_session, actor=_actor(admin), request_id=None, run_id=uuid4())

    assert caught.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "said", "status", "code"),
    [
        (504, "any", 504, "agent_record_unavailable"),
        (503, "any", 503, "agents_unavailable"),
        (503, "agent_record_off", 501, "agent_record_off"),
    ],
)
async def test_unread_record_is_told_apart_from_agents_down(
    db_session, monkeypatch, answer, said, status, code
):
    _peer(monkeypatch, answer, {"error": {"code": said}}, {})
    admin = await _admin(db_session)

    with pytest.raises(AppError) as error:
        await service.usage(db_session, actor=_actor(admin), request_id=None, params={})

    assert (error.value.status_code, error.value.code) == (status, code)
