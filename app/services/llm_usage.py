"""Caller-side LLM usage accounting. Core providers never touch SQL."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm.base import BaseLLMProvider, LLMError, LLMStructuredResult, SchemaT
from app.db import llm_usage as llm_usage_db
from app.db.session import async_session_factory


async def _record_failed_attempt(
    *,
    user_id: UUID,
    purpose: str,
    identity: tuple[str, str, str] | None,
    outcome: str,
) -> None:
    """Persist failure accounting without touching the caller transaction.

    An LLM failure normally makes the surrounding product operation roll
    back.  Usage accounting is useful operational data, but must never cause
    that product transaction to commit early.
    """
    if identity is None:
        return
    provider, model, key_source = identity
    try:
        async with async_session_factory() as accounting_db:
            await llm_usage_db.record(
                accounting_db,
                user_id=user_id,
                purpose=purpose,
                provider=provider,
                model=model,
                key_source=key_source,
                input_tokens=0,
                output_tokens=0,
                latency_ms=0,
                outcome=outcome,
            )
            await accounting_db.commit()
    except Exception:
        # Accounting must never hide the provider failure that the caller
        # needs to handle.  Do not use the caller's session as a fallback.
        return


async def generate_structured(
    db: AsyncSession,
    *,
    user_id: UUID,
    purpose: str,
    provider: BaseLLMProvider,
    prompt: str,
    schema: type[SchemaT],
) -> SchemaT:
    """Generate and stage a safe accounting row in the caller transaction."""
    try:
        result: LLMStructuredResult = await provider.generate_structured_with_usage(prompt, schema)
    except LLMError as exc:
        await _record_failed_attempt(
            user_id=user_id,
            purpose=purpose,
            identity=provider.usage_identity,
            outcome=exc.code,
        )
        raise
    if result.usage is not None:
        await llm_usage_db.record(
            db,
            user_id=user_id,
            purpose=purpose,
            provider=result.usage.provider,
            model=result.usage.model,
            key_source=result.usage.key_source,
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            latency_ms=result.usage.latency_ms,
            outcome="succeeded",
        )
    return result.value


class UsageRecordingProvider(BaseLLMProvider):
    """A caller-side decorator for flows that pass a provider through layers.

    It keeps SQL out of ``app.core.llm`` while ensuring each nested provider
    call in legacy research/matching is accounted for exactly once.
    """

    def __init__(
        self, inner: BaseLLMProvider, *, db: AsyncSession, user_id: UUID, purpose: str
    ) -> None:
        self._inner = inner
        self._db = db
        self._user_id = user_id
        self._purpose = purpose

    @property
    def usage_identity(self) -> tuple[str, str, str] | None:
        return self._inner.usage_identity

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        return (await self.generate_structured_with_usage(prompt, schema)).value

    async def generate_structured_with_usage(
        self, prompt: str, schema: type[SchemaT]
    ) -> LLMStructuredResult:
        try:
            result = await self._inner.generate_structured_with_usage(prompt, schema)
        except LLMError as exc:
            await _record_failed_attempt(
                user_id=self._user_id,
                purpose=self._purpose,
                identity=self._inner.usage_identity,
                outcome=exc.code,
            )
            raise
        if result.usage is not None:
            await llm_usage_db.record(
                self._db,
                user_id=self._user_id,
                purpose=self._purpose,
                provider=result.usage.provider,
                model=result.usage.model,
                key_source=result.usage.key_source,
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
                latency_ms=result.usage.latency_ms,
                outcome="succeeded",
            )
        return result

    async def aclose(self) -> None:
        await self._inner.aclose()
