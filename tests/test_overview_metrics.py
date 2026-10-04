from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.services import companies as companies_service


@pytest.mark.asyncio
async def test_response_rate_excludes_uncontacted_and_rejected_companies(monkeypatch):
    user_id = uuid4()
    now = datetime.now(UTC)

    async def stage_rows(db, *, user_id):
        return [
            ("researched", None, now),
            ("rejected", None, now),
            ("contacted", now - timedelta(days=2), now),
            ("responded", now - timedelta(days=3), now),
            ("interviewing", now - timedelta(days=4), now),
            ("closed", now - timedelta(days=5), now),
        ]

    async def sent_count(db, *, user_id):
        return 1

    monkeypatch.setattr(companies_service.companies_db, "list_stage_rows_for_overview", stage_rows)
    monkeypatch.setattr(companies_service.overview_db, "sent_outreach_count", sent_count)

    stats = await companies_service.get_overview_stats(
        object(), user_id=user_id, contacted_window_days=7
    )

    assert stats.contacted_companies == 4
    assert stats.replied_companies == 2
    assert stats.response_rate_percent == 50
    assert stats.sent_outreach_count == 1
    assert stats.contacted_within_window == 4
