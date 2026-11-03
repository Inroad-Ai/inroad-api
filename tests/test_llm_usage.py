from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.llm.base import (
    BaseLLMProvider,
    LLMStructuredResult,
    LLMTimeoutError,
    LLMUsage,
    SchemaT,
)
from app.db.admin import llm_usage as admin_llm_usage_db
from app.models.llm_usage_event import LLMUsageEvent
from app.models.user import User
from app.services import llm_usage


class _Extraction(BaseModel):
    value: str


class _Provider(BaseLLMProvider):
    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        return schema.model_validate({"value": prompt})

    async def generate_structured_with_usage(
        self, prompt: str, schema: type[SchemaT]
    ) -> LLMStructuredResult:
        return LLMStructuredResult(
            value=schema.model_validate({"value": prompt}),
            usage=LLMUsage(
                provider="openai",
                model="gpt-test",
                key_source="platform",
                input_tokens=12,
                output_tokens=34,
                latency_ms=56,
            ),
        )


class _FailingProvider(BaseLLMProvider):
    @property
    def usage_identity(self) -> tuple[str, str, str]:
        return "gemini", "gemini-test", "user"

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        raise LLMTimeoutError("provider timed out")


@pytest.mark.asyncio
async def test_caller_records_only_safe_llm_accounting(db_session):
    user = User(email=f"llm-usage-{uuid4()}@example.test")
    db_session.add(user)
    await db_session.flush()

    result = await llm_usage.generate_structured(
        db_session,
        user_id=user.id,
        purpose="resume_parse",
        provider=_Provider(),
        prompt="private resume text must never be stored",
        schema=_Extraction,
    )
    await db_session.commit()

    event = await db_session.scalar(select(LLMUsageEvent))
    assert result == _Extraction(value="private resume text must never be stored")
    assert event is not None
    assert (event.provider, event.model, event.key_source) == ("openai", "gpt-test", "platform")
    assert (event.input_tokens, event.output_tokens, event.latency_ms) == (12, 34, 56)
    assert event.outcome == "succeeded"
    assert "private resume" not in str(event.__dict__)


@pytest.mark.asyncio
async def test_admin_llm_usage_overview_is_utc_zero_filled(db_session):
    user = User(email=f"llm-overview-{uuid4()}@example.test")
    db_session.add(user)
    await db_session.flush()
    now = datetime(2026, 11, 3, 12, tzinfo=UTC)
    db_session.add(
        LLMUsageEvent(
            user_id=user.id,
            purpose="outreach_draft",
            provider="gemini",
            model="gemini-test",
            key_source="user",
            input_tokens=10,
            output_tokens=20,
            latency_ms=30,
            outcome="succeeded",
            created_at=now - timedelta(days=2),
        )
    )
    await db_session.commit()

    totals, providers, daily = await admin_llm_usage_db.overview(
        db_session, start_at=now - timedelta(days=3), end_at=now
    )
    assert totals == {
        "events": 1,
        "input_tokens": 10,
        "output_tokens": 20,
        "latency_ms": 30,
        "succeeded": 1,
    }
    assert providers == [
        {
            "provider": "gemini",
            "model": "gemini-test",
            "key_source": "user",
            "events": 1,
            "input_tokens": 10,
            "output_tokens": 20,
        }
    ]
    assert len(daily) == 4
    assert sum(point["events"] for point in daily) == 1


@pytest.mark.asyncio
async def test_per_user_recent_usage_uses_keyset_pagination(db_session):
    user = User(email=f"llm-pagination-{uuid4()}@example.test")
    db_session.add(user)
    await db_session.flush()
    for index in range(3):
        db_session.add(
            LLMUsageEvent(
                user_id=user.id,
                purpose="outreach_draft",
                provider="gemini",
                model="gemini-test",
                key_source="platform",
                input_tokens=index,
                output_tokens=index,
                latency_ms=index,
                outcome="succeeded",
            )
        )
    await db_session.flush()

    first = await admin_llm_usage_db.list_user_recent(db_session, user_id=user.id, limit=2)
    second = await admin_llm_usage_db.list_user_recent(
        db_session,
        user_id=user.id,
        before=(first[-1].created_at, first[-1].id),
        limit=2,
    )

    assert len(first) == 2
    assert len(second) == 1
    assert {row.id for row in first}.isdisjoint(row.id for row in second)


@pytest.mark.asyncio
async def test_caller_records_safe_failed_attempt(db_session, monkeypatch, test_database_url):
    user = User(email=f"llm-failure-{uuid4()}@example.test")
    accounting_engine = create_async_engine(test_database_url)
    accounting_factory = async_sessionmaker(accounting_engine, expire_on_commit=False)
    monkeypatch.setattr(llm_usage, "async_session_factory", accounting_factory)
    try:
        # The user must pre-exist because a truly independent accounting
        # transaction correctly observes the foreign key constraint.
        async with accounting_factory() as seed_db:
            seed_db.add(user)
            await seed_db.commit()

        pending_email = f"must-roll-back-{uuid4()}@example.test"
        db_session.add(User(email=pending_email))

        with pytest.raises(LLMTimeoutError):
            await llm_usage.generate_structured(
                db_session,
                user_id=user.id,
                purpose="company_research",
                provider=_FailingProvider(),
                prompt="private prompt that cannot appear in accounting",
                schema=_Extraction,
            )
        # The LLM helper must not commit the product transaction merely to
        # save its independent failure accounting row.
        await db_session.rollback()

        async with accounting_factory() as verification_db:
            event = await verification_db.scalar(
                select(LLMUsageEvent).where(LLMUsageEvent.user_id == user.id)
            )
            pending_user = await verification_db.scalar(
                select(User).where(User.email == pending_email)
            )
            assert event is not None
            assert pending_user is None
            assert (event.provider, event.model, event.key_source, event.outcome) == (
                "gemini",
                "gemini-test",
                "user",
                "llm_timeout",
            )
            assert (event.input_tokens, event.output_tokens, event.latency_ms) == (0, 0, 0)
            assert "private prompt" not in str(event.__dict__)
            await verification_db.execute(
                delete(LLMUsageEvent).where(LLMUsageEvent.user_id == user.id)
            )
            await verification_db.execute(delete(User).where(User.id == user.id))
            await verification_db.commit()
    finally:
        await accounting_engine.dispose()
