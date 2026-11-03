"""Persistence for LLM usage. Callers provide only safe accounting metadata."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.llm_usage_event import LLMUsageEvent


async def record(
    db: AsyncSession,
    *,
    user_id: UUID,
    purpose: str,
    provider: str,
    model: str,
    key_source: str,
    input_tokens: int | None,
    output_tokens: int | None,
    latency_ms: int | None,
    outcome: str,
) -> LLMUsageEvent:
    """Stage an event in the caller's transaction; never commit here."""
    row = LLMUsageEvent(
        user_id=user_id,
        purpose=purpose,
        provider=provider,
        model=model,
        key_source=key_source,
        input_tokens=max(0, input_tokens or 0),
        output_tokens=max(0, output_tokens or 0),
        latency_ms=max(0, latency_ms or 0),
        outcome=outcome,
    )
    db.add(row)
    await db.flush()
    return row
