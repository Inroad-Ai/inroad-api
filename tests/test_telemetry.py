from __future__ import annotations

from uuid import uuid4

import pytest

from app.core import telemetry


def test_sentry_scrubber_removes_request_and_user_data():
    event = {"request": {"data": "private"}, "user": {"email": "private"}, "tags": {"x": "y"}}
    assert telemetry._scrub_sentry_event(event, {}) == {"tags": {"x": "y"}}


def test_product_event_contains_only_stable_user_id(monkeypatch):
    captured: list[dict[str, object]] = []

    class Client:
        def capture(self, **kwargs):
            captured.append(kwargs)

    monkeypatch.setattr(telemetry, "_posthog_client", Client())
    user_id = uuid4()
    telemetry.capture_product_event(user_id=user_id, event="signup_completed")

    assert captured == [
        {"distinct_id": str(user_id), "event": "signup_completed", "properties": {}}
    ]


@pytest.mark.asyncio
async def test_worker_reports_unhandled_job_error(monkeypatch):
    from app.jobs.worker import _observe_job

    captured: list[BaseException] = []

    async def failing_job(_ctx):
        raise RuntimeError("worker failure")

    monkeypatch.setattr("app.jobs.worker.capture_exception", captured.append)
    with pytest.raises(RuntimeError, match="worker failure"):
        await _observe_job(failing_job)({})
    assert len(captured) == 1
