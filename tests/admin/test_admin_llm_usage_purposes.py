from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.models.llm_usage_event import LLMUsageEvent
from app.models.user import User
from app.services.admin import llm_usage as llm_usage_service


def _event(user: User, purpose: str, *, at: datetime, tokens: int, outcome: str = "succeeded"):
    return LLMUsageEvent(
        user_id=user.id,
        purpose=purpose,
        provider="gemini",
        model="gemini-test",
        key_source="platform",
        input_tokens=tokens,
        output_tokens=tokens // 10,
        latency_ms=400,
        outcome=outcome,
        created_at=at,
    )


@pytest.mark.asyncio
async def test_usage_is_split_by_purpose_with_document_purposes_always_present(db_session):
    now = datetime(2026, 12, 3, 12, tzinfo=UTC)
    first, second = User(email="one@example.test"), User(email="two@example.test")
    db_session.add_all((first, second))
    await db_session.flush()
    db_session.add_all(
        (
            _event(first, "resume_parse", at=now - timedelta(days=1), tokens=1000),
            _event(second, "resume_parse", at=now - timedelta(days=1), tokens=3000),
            _event(first, "resume_parse", at=now - timedelta(days=2), tokens=0, outcome="timeout"),
            _event(first, "outreach_draft", at=now - timedelta(days=1), tokens=500),
            # Outside the 7 day range.
            _event(first, "resume_parse", at=now - timedelta(days=20), tokens=9000),
        )
    )
    await db_session.flush()

    overview = await llm_usage_service.get_overview(db_session, range_="7d", now=now)
    purposes = {row.purpose: row for row in overview.by_purpose}

    resume = purposes["resume_parse"]
    assert (resume.events, resume.succeeded, resume.users) == (3, 2, 2)
    assert (resume.input_tokens, resume.output_tokens) == (4000, 400)
    assert len(resume.daily) == len(overview.daily)
    assert sum(point.input_tokens for point in resume.daily) == 4000
    assert purposes["outreach_draft"].input_tokens == 500

    career_arc = purposes["career_arc_parse"]
    assert (career_arc.events, career_arc.input_tokens) == (0, 0)
    assert len(career_arc.daily) == len(overview.daily)
