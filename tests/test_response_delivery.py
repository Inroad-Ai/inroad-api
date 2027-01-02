"""What happens to a reply on its way out: compression, the browser's permission to ask from
another origin, and what the request log says about the database."""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.core import query_stats
from app.core.compression import CompressionMiddleware
from app.core.logging import RequestLoggingMiddleware
from app.main import create_app


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()

    @app.get("/api/list")
    @app.get("/api/auth/me")
    def large() -> dict[str, str]:
        return {"text": "the same words " * 500}

    @app.get("/api/small")
    def small() -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/api/events")
    def events() -> StreamingResponse:
        return StreamingResponse(
            ("data: hi\n\n" * 500 for _ in range(3)), media_type="text/event-stream"
        )

    app.add_middleware(CompressionMiddleware)
    return TestClient(app)


def test_a_large_reply_is_compressed_and_reads_the_same(client):
    plain = client.get("/api/list", headers={"Accept-Encoding": "identity"})
    packed = client.get("/api/list", headers={"Accept-Encoding": "gzip"})

    assert "content-encoding" not in plain.headers
    assert packed.headers["content-encoding"] == "gzip"
    assert "accept-encoding" in packed.headers["vary"].lower()
    assert int(packed.headers["content-length"]) < int(plain.headers["content-length"]) / 10
    assert packed.json() == plain.json()


@pytest.mark.parametrize("path", ["/api/auth/me", "/api/small", "/api/events"])
def test_tokens_small_replies_and_event_streams_are_left_alone(client, path):
    assert "content-encoding" not in client.get(path, headers={"Accept-Encoding": "gzip"}).headers


def test_the_browser_may_remember_that_it_can_ask():
    client = TestClient(create_app())
    reply = client.options(
        "/api/goals",
        headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"},
    )
    assert reply.headers["access-control-max-age"] == "7200"


@pytest.fixture
def engine():
    engine = create_engine("sqlite://")
    query_stats.install(engine)
    yield engine
    engine.dispose()


def test_the_request_log_says_how_much_of_it_was_the_database(engine, caplog):
    app = FastAPI()

    @app.get("/two")
    def two() -> None:
        with engine.connect() as db:
            db.execute(text("select 1"))
            db.execute(text("select 2"))

    @app.get("/none")
    def none() -> None:
        return None

    app.add_middleware(RequestLoggingMiddleware)
    with caplog.at_level(logging.INFO, logger="app.access"):
        client = TestClient(app)
        client.get("/two")
        client.get("/none")

    first, second = (
        record.extra_fields for record in caplog.records if record.name == "app.access"
    )
    assert first["db_queries"] == 2
    assert first["db_ms"] >= 0
    assert second["db_queries"] == 0


def test_a_slow_query_is_logged_without_its_values(engine, caplog, monkeypatch):
    monkeypatch.setattr(query_stats, "SLOW_QUERY_MS", 0.0)

    with caplog.at_level(logging.WARNING, logger="app.db"), engine.connect() as db:
        db.execute(text("select :secret"), {"secret": "ada@example.com"})

    [record] = [r for r in caplog.records if r.name == "app.db"]
    assert "select" in record.extra_fields["statement"]
    assert "ada@example.com" not in str(record.extra_fields)
