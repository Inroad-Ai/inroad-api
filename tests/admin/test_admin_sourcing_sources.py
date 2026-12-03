from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.schemas.admin.sourcing import AdminSourcingSourcePage


def _source(**extra: object) -> dict[str, object]:
    return {
        "id": str(uuid4()),
        "domain": "example.com",
        "provider": "rss",
        "source_key": "example.com/feed",
        "kind": "news_feed",
        "last_fetched_at": None,
        "last_fetch_outcome": None,
        "consecutive_failures": 0,
        **extra,
    }


def test_paused_time_from_sourcing_reaches_the_console():
    paused_at = datetime(2026, 12, 3, 12, tzinfo=UTC)
    page = AdminSourcingSourcePage.model_validate(
        {"items": [_source(paused_at=paused_at.isoformat())], "provider_rollup": {}}
    )
    assert page.items[0].paused_at == paused_at


def test_source_without_paused_time_is_active():
    page = AdminSourcingSourcePage.model_validate({"items": [_source()], "provider_rollup": {}})
    assert page.items[0].paused_at is None
