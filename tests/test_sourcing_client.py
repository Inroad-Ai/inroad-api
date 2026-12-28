"""SourcingClient against httpx.MockTransport: request shape, status
handling, bounded retries, polling, and that it stays unreachable from the
product except through services/sourcing_research.py."""

from __future__ import annotations

import json
import pathlib
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.core.settings import settings
from app.schemas.sourcing import SourcingResearchRequest, SourcingRunStatus
from app.services import sourcing_client as sc

pytestmark = pytest.mark.asyncio

RUN_ID = uuid4()
TOKEN = "service-token-not-real"


def run_body(status: str = "pending", **extra) -> dict:
    return {
        "id": str(RUN_ID),
        "request_id": "req-1",
        "domain": "stripe.com",
        "status": status,
        "created_at": "2026-10-22T10:00:00Z",
        **extra,
    }


def error_body(code: str) -> dict:
    return {"error": {"code": code, "message": "internal detail must not leak", "details": {}}}


class Recorder:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


async def tokens(*, audience: str, scope: str) -> str:
    tokens.calls.append((audience, scope))
    return TOKEN


tokens.calls = []


def make_client(recorder: Recorder, *, max_attempts: int = 3) -> tuple[sc.SourcingClient, list]:
    sleeps: list[float] = []

    async def no_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    tokens.calls = []
    client = sc.SourcingClient(
        "http://sourcing.internal:8001/",
        tokens,
        http=httpx.AsyncClient(transport=httpx.MockTransport(recorder)),
        max_attempts=max_attempts,
        sleep=no_sleep,
    )
    return client, sleeps


async def test_submit_sends_the_contract_and_parses_the_202():
    recorder = Recorder(httpx.Response(202, json=run_body()))
    client, _ = make_client(recorder)

    run = await client.submit_research("https://www.Stripe.com/pricing", "req-1")

    request = recorder.requests[0]
    assert request.method == "POST"
    assert str(request.url) == "http://sourcing.internal:8001/v1/company-research"
    assert json.loads(request.content) == {"domain": "stripe.com", "request_id": "req-1"}
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert tokens.calls == [(sc.SOURCING_AUDIENCE, sc.SCOPE_RESEARCH_COLLECT)]
    assert run.id == RUN_ID
    assert run.status is SourcingRunStatus.pending
    assert run.is_terminal is False


async def test_invalid_input_is_rejected_before_any_request():
    recorder = Recorder()
    client, _ = make_client(recorder)

    with pytest.raises(sc.SourcingRequestRejected):
        await client.submit_research("127.0.0.1", "req-1")
    with pytest.raises(ValueError):
        SourcingResearchRequest(domain="stripe.com", request_id="")
    with pytest.raises(ValueError):
        SourcingResearchRequest(domain="stripe.com", request_id="x" * 256)
    assert recorder.requests == []


async def test_get_run_parses_every_status_and_tolerates_new_fields():
    for status in ("pending", "running", "completed", "failed"):
        body = run_body(status, some_future_field={"x": 1}, extraction={"fact_count": 3})
        if status == "failed":
            body["error"] = {"code": "abandoned", "message": "gone"}
        client, _ = make_client(Recorder(httpx.Response(200, json=body)))
        run = await client.get_run(RUN_ID)
        assert run.status.value == status
        assert run.is_terminal is (status in ("completed", "failed"))
    assert run.error is not None and run.error.code == "abandoned"


async def test_wait_polls_through_pending_and_running_to_completion():
    recorder = Recorder(
        httpx.Response(200, json=run_body("pending")),
        httpx.Response(200, json=run_body("running")),
        httpx.Response(200, json=run_body("completed")),
    )
    client, sleeps = make_client(recorder)

    run = await client.wait_for_run(RUN_ID, poll_interval=2.0, timeout=60.0)

    assert run.status is SourcingRunStatus.completed
    # Starts fast and backs off.
    assert sleeps == [0.25, 0.5]
    assert tokens.calls[-1] == (sc.SOURCING_AUDIENCE, sc.SCOPE_RESEARCH_READ)


async def test_a_failed_run_is_returned_not_raised():
    body = run_body("failed", error={"code": "discovery_failed", "message": "x"})
    client, _ = make_client(Recorder(httpx.Response(200, json=body)))

    run = await client.wait_for_run(RUN_ID)

    assert run.status is SourcingRunStatus.failed
    assert run.error.code == "discovery_failed"


async def test_wait_gives_up_at_its_deadline():
    recorder = Recorder(*[httpx.Response(200, json=run_body("running")) for _ in range(10)])
    client, _ = make_client(recorder)
    now = [0.0]

    async def advance(seconds: float) -> None:
        now[0] += seconds

    client._sleep = advance

    with pytest.raises(sc.SourcingWaitTimeout):
        await client.wait_for_run(RUN_ID, poll_interval=2.0, timeout=5.0, clock=lambda: now[0])
    # Reads at 0, 0.25, 0.75, 1.75 and 3.75 s; the next would pass 5 s.
    assert len(recorder.requests) == 5


async def test_the_wait_backs_off_to_its_cap():
    recorder = Recorder(
        *[httpx.Response(200, json=run_body("running")) for _ in range(6)],
        httpx.Response(200, json=run_body("completed")),
    )
    client, sleeps = make_client(recorder)

    await client.wait_for_run(RUN_ID, poll_interval=1.0, timeout=60.0)

    assert sleeps == [0.25, 0.5, 1.0, 1.0, 1.0, 1.0]


@pytest.mark.parametrize(
    ("status", "code", "error"),
    [
        (401, "unauthorized", sc.SourcingAuthError),
        (403, "forbidden", sc.SourcingAuthError),
        (404, "research_run_not_found", sc.SourcingRunNotFound),
        (409, "request_id_conflict", sc.SourcingConflict),
        (422, "invalid_domain", sc.SourcingRequestRejected),
        (418, "teapot", sc.SourcingProtocolError),
    ],
)
async def test_client_errors_are_typed_and_never_retried(status, code, error):
    recorder = Recorder(httpx.Response(status, json=error_body(code)))
    client, sleeps = make_client(recorder)

    with pytest.raises(error) as raised:
        await client.get_run(RUN_ID)

    assert len(recorder.requests) == 1
    assert sleeps == []
    assert "internal detail" not in str(raised.value)


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
async def test_server_errors_are_retried_then_succeed(status):
    recorder = Recorder(
        httpx.Response(status, json=error_body("busy")), httpx.Response(200, json=run_body())
    )
    client, sleeps = make_client(recorder)

    run = await client.get_run(RUN_ID)

    assert run.id == RUN_ID
    assert len(recorder.requests) == 2
    assert len(sleeps) == 1


async def test_retries_stop_at_the_attempt_limit():
    recorder = Recorder(*[httpx.Response(503, json=error_body("service_down")) for _ in range(5)])
    client, sleeps = make_client(recorder, max_attempts=3)

    with pytest.raises(sc.SourcingUnavailable, match="service_down"):
        await client.submit_research("stripe.com", "req-1")

    assert len(recorder.requests) == 3
    assert len(sleeps) == 2


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("refused"),
        httpx.ConnectTimeout("slow connect"),
        httpx.ReadTimeout("slow read"),
        httpx.RemoteProtocolError("dropped"),
    ],
)
async def test_transport_failures_and_timeouts_are_retried(failure):
    recorder = Recorder(failure, httpx.Response(202, json=run_body()))
    client, _ = make_client(recorder)

    run = await client.submit_research("stripe.com", "req-1")

    assert run.id == RUN_ID
    assert len(recorder.requests) == 2


async def test_persistent_transport_failure_becomes_unavailable():
    recorder = Recorder(*[httpx.ConnectError("refused") for _ in range(3)])
    client, _ = make_client(recorder)

    with pytest.raises(sc.SourcingUnavailable, match="ConnectError"):
        await client.get_run(RUN_ID)
    assert len(recorder.requests) == 3


async def test_a_retried_submit_reuses_the_same_request_id():
    recorder = Recorder(httpx.Response(502), httpx.Response(202, json=run_body()))
    client, _ = make_client(recorder)

    await client.submit_research("stripe.com", "req-1")

    bodies = [json.loads(r.content) for r in recorder.requests]
    assert bodies[0] == bodies[1] == {"domain": "stripe.com", "request_id": "req-1"}


async def test_malformed_or_mismatched_responses_are_protocol_errors():
    for reply in (
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"id": "nope"}),
        httpx.Response(200, json={**run_body(), "id": str(uuid4())}),
    ):
        client, _ = make_client(Recorder(reply))
        with pytest.raises(sc.SourcingProtocolError):
            await client.get_run(RUN_ID)
    client, _ = make_client(Recorder(httpx.Response(202, json={**run_body(), "request_id": "x"})))
    with pytest.raises(sc.SourcingProtocolError):
        await client.submit_research("stripe.com", "req-1")


async def test_redirects_are_not_followed_with_the_token():
    recorder = Recorder(httpx.Response(307, headers={"Location": "http://elsewhere/"}))
    client, _ = make_client(recorder)

    with pytest.raises(sc.SourcingProtocolError):
        await client.get_run(RUN_ID)
    assert len(recorder.requests) == 1


async def test_the_default_http_client_has_explicit_timeouts_and_no_env_proxy():
    client = sc.SourcingClient(
        "http://sourcing.internal", tokens, connect_timeout=1.5, read_timeout=7.0
    )
    try:
        assert client._http.timeout.connect == 1.5
        assert client._http.timeout.read == 7.0
        assert client._http.follow_redirects is False
        assert client._http.trust_env is False
    finally:
        await client.aclose()


async def test_from_settings_fails_closed_without_url_or_token_provider(monkeypatch):
    monkeypatch.setattr(settings, "sourcing_base_url", "")
    with pytest.raises(sc.SourcingNotConfigured):
        sc.SourcingClient.from_settings(tokens)

    monkeypatch.setattr(settings, "sourcing_base_url", "http://sourcing.internal")
    # No service key: independent of whatever the local .env holds.
    monkeypatch.setattr(settings, "service_token_key_id", "")
    monkeypatch.setattr(settings, "service_token_private_key", SecretStr(""))
    with pytest.raises(sc.SourcingNotConfigured):
        sc.SourcingClient.from_settings(None)

    client = sc.SourcingClient.from_settings(tokens)
    await client.aclose()


async def test_tokens_never_reach_the_logs(caplog):
    recorder = Recorder(httpx.ConnectError("refused"), httpx.Response(503), httpx.Response(500))
    client, _ = make_client(recorder)
    caplog.set_level("DEBUG")

    with pytest.raises(sc.SourcingUnavailable):
        await client.get_run(RUN_ID)

    assert TOKEN not in caplog.text


async def test_only_the_sourcing_research_service_imports_the_client():
    app_dir = pathlib.Path(sc.__file__).resolve().parents[1]
    importers = [
        path.relative_to(app_dir).as_posix()
        for path in app_dir.rglob("*.py")
        if path.name != "sourcing_client.py" and "sourcing_client" in path.read_text()
    ]
    assert sorted(importers) == [
        "pipelines/discover_candidates.py",
        "pipelines/founder_customers/services/buyers.py",
        "pipelines/founder_customers/services/founder_search.py",
        "pipelines/founder_customers/services/search_client.py",
        "pipelines/industry_explore/jobs/copy_industries.py",
        "pipelines/industry_explore/services/copy.py",
        "pipelines/industry_explore/services/industry_client.py",
        "pipelines/industry_explore/services/industry_requests.py",
        "pipelines/job_seeker/services/evidence.py",
        "pipelines/meet_people/services/people_search.py",
        "pipelines/meet_people/services/search_client.py",
        "pipelines/meet_people/services/team_pages.py",
        "services/company_backers.py",
        "services/company_funding.py",
        "services/discover_queries.py",
        "services/funded_companies.py",
        "services/job_people.py",
        "services/match_discovery.py",
        "services/onboarding/lookup.py",
        "services/onboarding/sources/domain_site.py",
        "services/people_search.py",
        "services/profile_found.py",
        "services/sourcing_research.py",
    ]


async def test_run_id_is_typed():
    client, _ = make_client(Recorder(httpx.Response(200, json=run_body())))
    run = await client.get_run(RUN_ID)
    assert isinstance(run.id, UUID)
