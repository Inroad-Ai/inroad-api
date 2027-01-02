"""Running an evaluation from the admin console, and its PDF report."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pdfplumber
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.admin_agent_observability import pdf, report, service
from app.admin_agent_observability.router import router
from app.admin_agent_observability.schemas import AgentEvalRunDetail
from app.core.admin_audit import AdminAuditAction
from app.core.admin_auth import AdminActor, require_admin, require_admin_write
from app.core.errors import error_body
from app.db.session import get_db
from app.main import app as main_app
from app.models.admin_audit_event import AdminAuditEvent
from app.models.admin_user import AdminUser

KEY = "sk-test-very-secret-key"
START = {
    "judges": [
        {"provider": "anthropic", "model": "claude-opus-5-6", "api_key": f" {KEY}\n"},
        {"provider": "gemini", "model": "models/gemini-x", "api_key": "  "},
    ],
    "limit": 10,
    "days": 7,
}
BASE = "/admin/agent-observability/evals"
NOW = datetime(2027, 1, 1, 6, 30, tzinfo=UTC)


class Peer:
    """inroad-agents: answers by path, and keeps what it was sent."""

    def __init__(self) -> None:
        self.answers: dict[str, tuple[int, Any]] = {}
        self.seen: list[tuple[str, str, str, Any]] = []
        self.scope = ""

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path.removeprefix("/v1/observability/evals")
        self.seen.append((request.method, path, self.scope, body))
        status, answer = self.answers[path]
        return httpx.Response(status, json=answer)

    async def signer(self, *, audience: str, scope: str) -> str:
        self.scope = scope
        return "token"


@pytest.fixture
def peer(monkeypatch: pytest.MonkeyPatch) -> Peer:
    fake, original = Peer(), service.AdminPeerClient

    def client(**kwargs: Any) -> Any:
        transport = httpx.MockTransport(fake.handler)
        return original(**kwargs, transport=transport, signer=fake.signer)

    monkeypatch.setattr(service.settings, "agents_base_url", "http://agents")
    monkeypatch.setattr(service, "AdminPeerClient", client)
    return fake


@pytest.fixture
async def call(db_session: Any):
    """Calls the admin routes as an admin with a given role."""
    app = FastAPI(exception_handlers=main_app.exception_handlers)
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db_session
    admins: dict[str, AdminUser] = {}

    async def send(method: str, path: str, *, role: str = "operator", **kwargs: Any) -> Any:
        if role not in admins:
            email = f"{role}-{uuid4().hex[:6]}@example.test"
            admins[role] = AdminUser(email=email, name="Admin", role=role)
            db_session.add(admins[role])
            await db_session.flush()
        actor = AdminActor(
            user=admins[role],
            session_id=uuid4(),
            session_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        app.dependency_overrides[require_admin] = lambda: actor
        app.dependency_overrides[require_admin_write] = lambda: actor
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, BASE + path, **kwargs)

    return send


async def _events(db_session: Any) -> list[AdminAuditEvent]:
    return list(await db_session.scalars(select(AdminAuditEvent)))


# --- running one ---


@pytest.mark.asyncio
async def test_a_start_reaches_agents_with_the_key_and_the_audit_without_it(call, peer, db_session):
    batch_id = str(uuid4())
    peer.answers["/judge"] = (202, {"batch_id": batch_id})

    response = await call("POST", "/judge", json=START)

    assert (response.status_code, response.json()) == (202, {"batch_id": batch_id})
    ((method, path, scope, sent),) = peer.seen
    assert (method, path, scope) == ("POST", "/judge", "observability:evaluate")
    assert sent == {
        "judges": [
            {"provider": "anthropic", "model": "claude-opus-5-6", "api_key": KEY},
            {"provider": "gemini", "model": "models/gemini-x", "api_key": None},
        ],
        "limit": 10,
        "days": 7,
    }
    (event,) = await _events(db_session)
    assert (event.action, event.target_id) == (AdminAuditAction.EVALS_RUN.value, batch_id)
    assert event.details == {
        "operation": "agent_runs.start_evaluation",
        "judges": [
            {"provider": "anthropic", "model": "claude-opus-5-6", "typed_key": True},
            {"provider": "gemini", "model": "models/gemini-x", "typed_key": False},
        ],
        "limit": 10,
        "days": 7,
    }


@pytest.mark.asyncio
async def test_the_models_of_a_key_are_listed(call, peer, db_session):
    peer.answers["/judge/models"] = (200, {"models": ["a", "b"]})

    body = {"provider": "openai", "api_key": KEY}
    response = await call("POST", "/judge/models", json=body)

    assert response.json() == {"models": ["a", "b"]}
    assert peer.seen == [("POST", "/judge/models", "observability:evaluate", body)]
    (event,) = await _events(db_session)
    assert event.details["provider"] == "openai" and KEY not in str(event.details)


@pytest.mark.asyncio
async def test_reading_needs_support_and_running_needs_operator(
    call, peer, db_session, monkeypatch
):
    async def quiet(*_: Any) -> None: ...

    monkeypatch.setattr("app.core.admin_auth._record_denied", quiet)
    setup = {"available": True, "reason": None, "providers": [], "running_batch": None}
    peer.answers["/judge"] = (200, setup)

    assert (await call("GET", "/judge", role="support")).json() == setup
    assert peer.seen[-1][2] == "observability:read"
    assert (await call("GET", "/judge", role="viewer")).status_code == 403
    peer.seen.clear()
    for path, body in (("/judge", START), ("/judge/models", {"provider": "openai"})):
        refused = await call("POST", path, role="support", json=body)
        assert (refused.status_code, peer.seen) == (403, [])


@pytest.mark.asyncio
async def test_the_progress_of_a_batch_is_read_without_filling_the_audit_log(
    call, peer, db_session
):
    batch = {
        "id": str(uuid4()),
        "status": "running",
        "error": None,
        "limit": 10,
        "days": 7,
        "started_at": "2027-01-01T06:30:00Z",
        "ended_at": None,
        "turns": None,
        "left_out": 0,
        "judges": [
            {
                "provider": "gemini",
                "model": "m",
                "status": "waiting",
                "scored": 0,
                "not_scored": 0,
                "passed": 0,
                "error": None,
                "run_id": None,
            }
        ],
    }
    peer.answers[f"/judge/batches/{batch['id']}"] = (200, batch)

    assert (await call("GET", f"/judge/batches/{batch['id']}", role="support")).json() == batch
    assert await _events(db_session) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("code", service._EVALUATION_ERRORS)
async def test_what_went_wrong_is_said_in_our_own_words(call, peer, db_session, code):
    status, message = service._EVALUATION_ERRORS[code]
    peer.answers["/judge"] = (status, error_body(code, f"refused {KEY}"))

    response = await call("POST", "/judge", json=START)

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert response.json()["error"]["message"] == message
    assert KEY not in response.text
    (event,) = await _events(db_session)
    assert (event.action, event.outcome) == (AdminAuditAction.EVALS_RUN.value, "failed")
    assert (event.details["error"], event.details["judges"][0]["typed_key"]) == (code, True)
    assert KEY not in str(event.details)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "answer", "expected", "code"),
    [
        (500, error_body("internal_error", "x"), 503, "agents_unavailable"),
        (403, error_body("insufficient_scope", "x"), 502, "agents_unavailable"),
        (422, error_body("validation_error", "x"), 422, "invalid_evaluation"),
        (409, {"error": {"code": "Not A Code!"}}, 502, "agents_unavailable"),
        (409, ["not an object"], 502, "agents_unavailable"),
    ],
)
async def test_any_other_answer_keeps_its_usual_error(
    call, peer, db_session, status, answer, expected, code
):
    peer.answers["/judge"] = (status, answer)
    response = await call("POST", "/judge", json=START)
    assert (response.status_code, response.json()["error"]["code"]) == (expected, code)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "judges",
    [
        [],
        [{"provider": "openai", "model": "m", "api_key": KEY}] * 2,
        [{"provider": "openai", "model": f"m{n}", "api_key": KEY} for n in range(5)],
        [{"provider": "other", "model": "m", "api_key": KEY}],
        [{"provider": "openai", "model": "two words", "api_key": KEY}],
        [{"provider": "openai", "model": "m", "api_key": f"{KEY} {KEY}"}],
        [{"provider": "openai", "model": "m", "api_key": KEY * 30}],
    ],
)
async def test_a_bad_request_is_refused_without_repeating_the_key(call, peer, db_session, judges):
    response = await call("POST", "/judge", json={"judges": judges})
    assert (response.status_code, peer.seen) == (422, [])
    assert KEY not in response.text


# --- the report ---


def _case(asked: str, answer: str = "yes", score: float | None = 92, **said: Any) -> dict[str, Any]:
    passed = score is not None and answer != "no"
    checks = (
        {} if score is None else {n: {"reason": "Seen.", "answer": "yes"} for n in report.CHECKS}
    )
    if checks:
        checks["grounded"] = {"reason": f"The {asked} part was checked.", "answer": answer}
        said = {"main_problem": "none" if passed else "invented_facts", **said}
    return {
        "case": f"{asked} [{abs(hash(asked)) % 10**8}]",
        "passed": passed,
        "score": score,
        "reason": f"invented facts: {asked} was wrong" if checks and not passed else "All good.",
        "latency_ms": 900,
        "got": {"asked": asked, "answer": "It said so.", "error": None, **checks, **said},
        "user_id": None,
        "thread_id": None,
        "job_id": None,
    }


def _detail(judge: str | None, cases: list[dict[str, Any]], **run: Any) -> dict[str, Any]:
    passed = sum(c["passed"] for c in cases)
    return {
        "run": {
            "id": str(uuid4()),
            "kind": "ask_judge" if judge else "planner",
            "label": None,
            "provider": None,
            "model": "gemini-3.5-flash-lite",
            "status": "done",
            "started_at": NOW.isoformat(),
            "ended_at": NOW.isoformat(),
            "cases": len(cases),
            "passed": passed,
            "failed": len(cases) - passed,
            "pass_rate": passed / len(cases) if cases else None,
            "avg_latency_ms": 900,
            "slowest_latency_ms": 900,
            "judge_provider": "anthropic" if judge else None,
            "judge_model": judge,
            "judge_tokens": 12345 if judge else None,
            **run,
        },
        "cases": cases,
    }


def _made(*details: dict[str, Any]) -> tuple[list[str], bytes]:
    data = report.make([AgentEvalRunDetail.model_validate(d) for d in details], made_at=NOW)
    with pdfplumber.open(io.BytesIO(data)) as found:
        return [" ".join((page.extract_text() or "").split()) for page in found.pages], data


def test_the_report_compares_the_models_and_tells_each_story() -> None:
    first = [
        _case("find jobs in Lahore"),
        _case("who leads Acme", "no", 41, suggested_fix="Cite it."),
    ]
    second = [_case("find jobs in Lahore", score=88), _case("who leads Acme", "partly", 75)]
    stopped = _case("write to Bo", score=None)
    (front, *rest), _ = _made(
        _detail("claude-opus-5-6", [*first, stopped], not_scored=2),
        _detail("gpt-6-luna", [*second, stopped], judge_provider="openai"),
    )

    assert "Evaluation report" in front and "1 Jan 2027, 06:30 UTC" in front
    assert "Anthropic 1 Jan 2027 3 1 33% 66 2 12,345" in front
    # The turn that stopped was never shown to a model, so they cannot agree on it.
    assert "same result on 1 of 2 shared turns (50%)" in front
    assert front.index("who leads Acme") < front.index("find jobs in Lahore")
    assert "Failed 41 Passed 75 No" in front and "Not scored means" in front
    one = rest[0]
    assert "answers written by gemini-3.5-flash-lite" in one
    assert "Based on real data 1 0 1 0" in one
    assert "Invented facts 1" in one and "Stopped before an answer 1" in one
    assert "Based on real data: no. The who leads Acme part was checked." in one
    assert "Suggested fix: Cite it." in one
    assert one.index("who leads Acme was wrong") < one.index("find jobs in Lahore")
    assert front.endswith("Page 1 of 3") and "[?]" not in front + one


def test_many_long_turns_run_over_pages_with_their_header_and_nothing_lost() -> None:
    cases = [_case(f"question {n} " + "about a long subject " * 30, "no", 30) for n in range(20)]
    pages, data = _made(_detail("claude-opus-5-6", cases))
    assert len(pages) > 3 and all(f"Page {n} of {len(pages)}" in p for n, p in enumerate(pages, 1))
    text = " ".join(pages)
    assert all(f"question {n} about" in text for n in range(20))
    assert all("What was asked, and what the model said" in p for p in pages[2:])
    with pdfplumber.open(io.BytesIO(data)) as found:
        for page in found.pages:
            assert all(c["x0"] >= pdf.MARGIN - 1 and c["x1"] <= 548 for c in page.chars)
            assert all(c["bottom"] < 842 - 25 for c in page.chars)


def test_letters_the_fonts_do_not_have_are_marked_and_explained() -> None:
    asked = "نوکری تلاش کریں 🚀 café “now” • 求人 → €5"
    pages, _ = _made(_detail("claude-opus-5-6", [_case(asked)]))
    text = " ".join(pages)
    assert "[?] café “now” - [?] -> €5" in text
    assert "marks letters or symbols this file cannot show" in text
    plain, _ = _made(_detail("claude-opus-5-6", [_case("plain")]))
    assert "About this file" not in " ".join(plain)


def test_an_eval_without_a_judge_and_an_empty_one_are_reported_too() -> None:
    case = {**_case("x"), "case": "new_founder", "score": None, "got": {"by": "planner"}}
    case |= {"passed": False, "reason": "fell back to the playbook"}
    pages, _ = _made(_detail(None, [case]), _detail(None, []))
    text = " ".join(pages)
    assert "Test results for Introlee's agents" in text and "The six questions" not in text
    assert "Failed new founder Fell back to the playbook" in text
    assert "This run saved no cases." in text


@pytest.mark.asyncio
async def test_the_report_downloads_the_chosen_runs_and_is_audited(call, peer, db_session):
    detail = _detail("claude-opus-5-6", [_case("find jobs")])
    run_id = detail["run"]["id"]
    peer.answers[f"/runs/{run_id}"] = (200, detail)

    response = await call("GET", "/report", role="support", params={"run": [run_id, run_id]})

    assert response.status_code == 200 and response.content.startswith(b"%PDF-")
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    name = f"introlee-evaluation-{datetime.now(UTC):%Y-%m-%d}.pdf"
    assert response.headers["content-disposition"] == f'attachment; filename="{name}"'
    assert [path for _, path, _, _ in peer.seen] == [f"/runs/{run_id}"]
    (event,) = await _events(db_session)
    assert event.action == AdminAuditAction.RUNS_VIEW.value
    assert event.details == {"operation": "agent_runs.download_eval_report", "runs": [run_id]}


@pytest.mark.asyncio
async def test_with_no_run_chosen_it_takes_the_newest_of_each_model(call, peer, db_session):
    new, old, other = (_detail(m, [_case("a")]) for m in ("claude", "claude", "gpt"))
    items = [d["run"] for d in (new, other, old)]
    peer.answers["/runs"] = (200, {"items": items, "next_cursor": None, "kinds": []})
    for detail in (new, old, other):
        peer.answers[f"/runs/{detail['run']['id']}"] = (200, detail)

    assert (await call("GET", "/report")).status_code == 200
    read = {path for _, path, _, _ in peer.seen}
    assert read == {"/runs", f"/runs/{items[0]['id']}", f"/runs/{items[1]['id']}"}

    peer.answers["/runs"] = (200, {"items": [], "next_cursor": None, "kinds": []})
    none = await call("GET", "/report")
    assert (none.status_code, none.json()["error"]["code"]) == (404, "no_evaluation_yet")
    too_many = await call("GET", "/report", params={"run": [str(uuid4()) for _ in range(9)]})
    assert too_many.status_code == 422


@pytest.mark.asyncio
async def test_a_run_that_is_gone_is_a_404(call, peer, db_session):
    gone = UUID(int=7)
    peer.answers[f"/runs/{gone}"] = (404, {"detail": "Eval run not found"})
    response = await call("GET", "/report", params={"run": str(gone)})
    assert response.status_code == 404
