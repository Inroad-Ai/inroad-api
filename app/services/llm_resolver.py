"""Resolves which LLM provider a request should use for a given purpose:
the user's own key when they've assigned one, the platform default
otherwise. Resolution order is explicit and tested - assigned user key first,
platform default second - and a missing key never crashes the request."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.llm.base import (
    BaseLLMProvider,
    LLMAuthenticationError,
    LLMUserKeyRejectedError,
    SchemaT,
)
from app.core.llm.provider import build_llm_provider, get_llm_provider
from app.db import llm_assignments as llm_assignments_db
from app.db.session import get_db
from app.services.connectors import connections as connections_service


class _UserKeyProvider(BaseLLMProvider):
    """Wraps a provider built from a user's own key so that a rejection
    surfaces as a distinct error the UI can act on, and the stored key is
    marked invalid. No silent fallback to the platform key: the user chose
    their own bill and quota, so a dead key is their problem to fix, not a
    reason to quietly charge us."""

    def __init__(
        self,
        inner: BaseLLMProvider,
        *,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
    ) -> None:
        self._inner = inner
        self._db = db
        self._user_id = user_id
        self._provider = provider

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        try:
            return await self._inner.generate_structured(prompt, schema)
        except LLMAuthenticationError as exc:
            await connections_service.mark_connection_invalid(
                self._db, user_id=self._user_id, provider=self._provider
            )
            raise LLMUserKeyRejectedError(
                f"Your {self._provider} API key was rejected. Update it in settings."
            ) from exc

    async def aclose(self) -> None:
        await self._inner.aclose()


@dataclass
class ResolvedLLM:
    provider: BaseLLMProvider
    # True only on the user-key path, where we own the SDK client and must
    # close it. The platform default is a shared singleton we never close.
    owns_client: bool

    async def aclose(self) -> None:
        if self.owns_client:
            await self.provider.aclose()


async def resolve_provider(db: AsyncSession, *, user_id: UUID, purpose: str) -> ResolvedLLM:
    assignment = await llm_assignments_db.get_assignment(db, user_id=user_id, purpose=purpose)
    if assignment is not None:
        api_key = await connections_service.get_decrypted_key(
            db, user_id=user_id, provider=assignment.provider
        )
        # A missing key means the user deleted the connection but left the
        # assignment: fall back to the platform default rather than crash.
        if api_key:
            inner = build_llm_provider(
                provider=assignment.provider, api_key=api_key, model=assignment.model
            )
            wrapped = _UserKeyProvider(inner, db=db, user_id=user_id, provider=assignment.provider)
            return ResolvedLLM(provider=wrapped, owns_client=True)
    return ResolvedLLM(provider=get_llm_provider(), owns_client=False)


def require_llm_provider(purpose: str):
    """A FastAPI dependency that hands the route the right provider for this
    user and purpose, and closes a per-request user-key client when the
    request ends."""

    async def dependency(
        user_id: UUID = Depends(require_user_id),
        db: AsyncSession = Depends(get_db),
    ) -> AsyncGenerator[BaseLLMProvider, None]:
        resolved = await resolve_provider(db, user_id=user_id, purpose=purpose)
        try:
            yield resolved.provider
        finally:
            await resolved.aclose()

    return dependency
