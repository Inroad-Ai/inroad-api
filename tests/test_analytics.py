"""core/analytics.py: off by default, only listed events and labels, never raises."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
from typing import Any, get_args
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI

from app.core import analytics
from app.core.analytics import Event, Source
from app.core.settings import Settings, settings
from app.goals.schemas import GoalStatus
from app.jobs import worker
from app.journeys.registry import JOURNEYS
from app.models.company import STAGE_VALUES as COMPANY_STAGES
from app.models.match_rating import VERDICT_VALUES
from app.models.outreach_draft import CHANNEL_VALUES
from app.models.person import STAGE_VALUES as PERSON_STAGES
from app.models.saved_item import SAVED_KINDS
from app.pipelines.founder_customers.models.founder_deal import RESULT_VALUES
from app.routers import internal_agents, internal_workspace
from app.schemas.connection import ConnectionProvider
from app.schemas.notification import NotificationAction

USER = UUID("11111111-1111-4111-8111-111111111111")


class FakeClient:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args, self.kwargs = args, kwargs
        self.events: list[dict[str, Any]] = []
        self.closed = False

    def capture(self, event: str, **kwargs: Any) -> None:
        self.events.append({"event": event, **kwargs})

    async def shutdown(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    monkeypatch.setattr(analytics, "_client", None)
    monkeypatch.setattr(analytics, "_process_source", Source.user)
    monkeypatch.setattr(settings, "env", "staging")


@pytest.fixture
def turned_on(monkeypatch):
    monkeypatch.setattr(settings, "posthog_enabled", True)
    monkeypatch.setattr(settings, "posthog_project_key", "phc_test")


@pytest.fixture
def sent(monkeypatch) -> list[dict[str, Any]]:
    fake = FakeClient()
    monkeypatch.setattr(analytics, "_client", fake)
    return fake.events


# --- off ---


def test_off_and_us_by_default(monkeypatch):
    for name in ("ENABLED", "PROJECT_KEY", "HOST"):
        monkeypatch.delenv(f"INROAD_POSTHOG_{name}", raising=False)
    defaults = Settings(_env_file=None, env="test")
    assert defaults.posthog_enabled is False
    assert defaults.posthog_project_key == ""
    assert defaults.posthog_host == "https://us.i.posthog.com"


@pytest.mark.parametrize(("enabled", "key"), [(False, "phc_test"), (True, ""), (True, "  ")])
async def test_no_client_unless_on_with_a_key(monkeypatch, enabled, key):
    monkeypatch.setattr(settings, "posthog_enabled", enabled)
    monkeypatch.setattr(settings, "posthog_project_key", key)
    monkeypatch.setattr(analytics, "AsyncPosthog", lambda *a, **k: pytest.fail("client built"))
    analytics.startup_analytics(Source.user)
    analytics.capture(Event.goal_created, user_id=USER, journey="founder")
    await analytics.shutdown_analytics()


# --- what is sent ---


def test_sends_the_event_with_source_and_environment(sent):
    analytics.capture(Event.goal_created, user_id=USER, journey="founder")
    assert sent == [
        {
            "event": "goal_created",
            "distinct_id": str(USER),
            "properties": {"journey": "founder", "source": "user", "environment": "staging"},
            "options": {"process_person_profile": True},
        }
    ]


def test_labels_without_a_value_are_left_out(sent):
    analytics.capture(
        Event.search_finished,
        user_id=USER,
        journey="founder",
        result="completed",
        error_code=None,
        duration_seconds=12,
    )
    assert "error_code" not in sent[0]["properties"]
    assert sent[0]["properties"]["duration_seconds"] == 12


def test_from_is_usable_as_a_label(sent):
    analytics.capture(
        Event.stage_changed,
        user_id=USER,
        **{"type": "person", "from": "found", "to": "contacted"},
    )
    assert sent[0]["properties"]["from"] == "found"


def test_a_deleted_account_is_not_named(sent):
    analytics.capture(Event.account_deleted, user_id=None)
    analytics.capture(Event.account_deleted, user_id=None)
    first, second = sent
    assert first["distinct_id"] != second["distinct_id"]
    assert first["options"] == {"process_person_profile": False}


# --- what is refused ---


@pytest.mark.parametrize(
    ("event", "labels"),
    [
        (Event.goal_created, {"title": "Find a job at Acme"}),
        (Event.goal_created, {"journey": "sam@example.com"}),
        (Event.search_finished, {"error_code": "Could not reach sam@example.com"}),
        (Event.search_finished, {"duration_seconds": -1}),
        (Event.search_finished, {"duration_seconds": True}),
        (Event.assistant_message_sent, {"has_files": "secret.pdf"}),
        (Event.account_connected, {"provider": "sam"}),
        # Would overwrite what the module itself sets.
        (Event.goal_created, {"source": "agent"}),
    ],
)
def test_other_labels_drop_the_event_and_keep_the_value_out_of_the_log(sent, caplog, event, labels):
    with caplog.at_level(logging.ERROR):
        analytics.capture(event, user_id=USER, **labels)
    assert sent == []
    (name, value), *_ = labels.items()
    assert f"label {name} not allowed" in caplog.text
    if isinstance(value, str) and value != "agent":
        assert value not in caplog.text


@pytest.mark.parametrize(
    ("event", "user_id"), [(Event.account_deleted, USER), (Event.signed_up, None)]
)
def test_wrong_use_of_user_id_is_dropped(sent, event, user_id):
    analytics.capture(event, user_id=user_id)
    assert sent == []


def test_every_event_lists_its_labels():
    assert set(analytics.LABELS) == set(Event)
    assert len(Event) == 30


@pytest.mark.parametrize(
    ("event", "label", "values"),
    [
        (Event.goal_created, "journey", list(JOURNEYS)),
        (Event.goal_status_changed, "status", get_args(GoalStatus)),
        (Event.stage_changed, "to", [*COMPANY_STAGES, *PERSON_STAGES]),
        (Event.draft_created, "channel", CHANNEL_VALUES),
        (Event.match_rated, "verdict", VERDICT_VALUES),
        (Event.item_saved, "kind", SAVED_KINDS),
        (Event.deal_result_saved, "result", RESULT_VALUES),
        (Event.notification_action_taken, "action", [a.value for a in NotificationAction]),
        (Event.account_connected, "provider", get_args(ConnectionProvider)),
    ],
)
def test_labels_accept_every_value_the_app_uses(event, label, values):
    assert values
    refused = [v for v in values if not analytics.LABELS[event][label](v)]
    assert refused == []


# --- failures stay inside ---


def test_a_failing_client_does_not_reach_the_caller(monkeypatch):
    class Broken(FakeClient):
        def capture(self, event: str, **kwargs: Any) -> None:
            raise RuntimeError("queue broke")

    monkeypatch.setattr(analytics, "_client", Broken())
    analytics.capture(Event.signed_up, user_id=USER, method="google")


async def test_shutdown_gives_up_after_the_limit(monkeypatch):
    class Stuck(FakeClient):
        async def shutdown(self) -> None:
            await asyncio.Event().wait()

    monkeypatch.setattr(analytics, "_client", Stuck())
    monkeypatch.setattr(analytics, "SHUTDOWN_TIMEOUT_SECONDS", 0.01)
    await asyncio.wait_for(analytics.shutdown_analytics(), 2)
    assert analytics._client is None


# --- who did it ---


async def test_agent_requests_are_marked_and_do_not_mark_others(sent):
    app = FastAPI()
    agents = APIRouter(dependencies=[Depends(analytics.mark_agent_request)])

    async def act() -> None:
        analytics.capture(Event.project_created, user_id=uuid4())

    agents.add_api_route("/agent", act, methods=["POST"])
    app.include_router(agents)
    app.add_api_route("/person", act, methods=["POST"])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # Each in a task of its own, as the server runs them.
        for path in ("/agent", "/person"):
            await asyncio.create_task(client.post(path))
    assert [e["properties"]["source"] for e in sent] == ["agent", "user"]


@pytest.mark.parametrize("module", [internal_agents, internal_workspace])
def test_every_internal_agent_route_is_marked(module):
    for route in module.router.routes:
        calls = [d.dependency for d in route.dependencies]
        assert analytics.mark_agent_request in calls, route.path


async def test_worker_starts_and_stops_analytics_as_the_system(monkeypatch, turned_on):
    async def nothing() -> None:
        return None

    monkeypatch.setattr(worker, "startup_arq_pool", nothing)
    monkeypatch.setattr(worker, "shutdown_arq_pool", nothing)
    monkeypatch.setattr(analytics, "AsyncPosthog", FakeClient)
    await worker._on_startup({})
    fake = analytics._client
    analytics.capture(Event.reply_received, user_id=USER, journey="founder")
    await worker._on_shutdown({})
    assert fake.events[0]["properties"]["source"] == "system"
    assert fake.closed


async def test_api_starts_and_stops_analytics(monkeypatch, turned_on):
    from app import main

    async def nothing() -> None:
        return None

    for name in (
        "startup_http_client",
        "shutdown_http_client",
        "startup_arq_pool",
        "shutdown_arq_pool",
    ):
        monkeypatch.setattr(main, name, nothing)
    monkeypatch.setattr(analytics, "AsyncPosthog", FakeClient)
    async with main.lifespan(main.app):
        fake = analytics._client
        assert fake.args == ("phc_test",)
        assert fake.kwargs["host"] == settings.posthog_host
    assert fake.closed


# --- the real PostHog client, against a local server ---


async def test_what_really_leaves_the_app(monkeypatch, turned_on):
    bodies: list[dict[str, Any]] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        length = int(head.split("content-length:")[1].split("\r\n")[0])
        raw = await reader.readexactly(length)
        bodies.append(json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw))
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Length: 2\r\nConnection: close\r\n\r\n{}"
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(settings, "posthog_host", f"http://127.0.0.1:{port}")
    try:
        analytics.startup_analytics(Source.user)
        analytics.capture(Event.goal_created, user_id=USER, journey="founder")
        await analytics.shutdown_analytics()
    finally:
        server.close()

    (body,) = bodies
    (event,) = body["batch"]
    assert event["event"] == "goal_created"
    assert event["distinct_id"] == str(USER)
    ours = {k: v for k, v in event["properties"].items() if not k.startswith("$")}
    assert ours == {"journey": "founder", "source": "user", "environment": "staging"}
