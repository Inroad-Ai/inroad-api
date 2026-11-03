"""Resolves which LLM provider a request should use for a given purpose:
the user's own key when they've assigned one, the platform default
otherwise. A deleted key falls back to the default; a rejected one fails."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.llm.base import (
    BaseLLMProvider,
    LLMAuthenticationError,
    LLMBadRequestError,
    LLMRateLimitError,
    LLMStructuredResult,
    LLMUserKeyRateLimitedError,
    LLMUserKeyRejectedError,
    LLMUserRequestRejectedError,
    SchemaT,
)
from app.core.llm.provider import build_llm_provider, get_llm_provider
from app.db import llm_assignments as llm_assignments_db
from app.db.session import get_db
from app.services.connectors import connections as connections_service


class _UserKeyProvider(BaseLLMProvider):
    """Wraps a provider built from a user's own key so its failures surface
    as errors that point the user at their key, never at the platform."""

    def __init__(
        self,
        inner: BaseLLMProvider,
        *,
        db: AsyncSession,
        user_id: UUID,
        provider: str,
        model: str,
    ) -> None:
        self._inner = inner
        self._db = db
        self._user_id = user_id
        self._provider = provider
        self._model = model

    @property
    def usage_identity(self) -> tuple[str, str, str]:
        return self._provider, self._model, "user"

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        return (await self.generate_structured_with_usage(prompt, schema)).value

    async def generate_structured_with_usage(
        self, prompt: str, schema: type[SchemaT]
    ) -> LLMStructuredResult:
        try:
            result = await self._inner.generate_structured_with_usage(prompt, schema)
            return (
                result
                if result.usage is None
                else LLMStructuredResult(
                    value=result.value, usage=replace(result.usage, key_source="user")
                )
            )
        except LLMAuthenticationError as exc:
            await connections_service.mark_connection_invalid(
                self._db, user_id=self._user_id, provider=self._provider
            )
            raise _rejected(self._provider) from exc
        except LLMRateLimitError as exc:
            raise LLMUserKeyRateLimitedError(
                f"Your {self._provider} API key hit its rate limit or quota. Try again later."
            ) from exc
        except LLMBadRequestError as exc:
            raise LLMUserRequestRejectedError(
                f"{self._provider} refused the request. Check that model {self._model!r} "
                "is available to your key.",
                details=exc.details,
            ) from exc

    async def aclose(self) -> None:
        await self._inner.aclose()


def _rejected(provider: str) -> LLMUserKeyRejectedError:
    return LLMUserKeyRejectedError(
        f"Your {provider} API key was rejected. Update it in Integrations, "
        "or switch this feature back to the platform default."
    )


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
    if assignment is None:
        return _platform_default()
    connection_status = await connections_service.get_connection_status(
        db, user_id=user_id, provider=assignment.provider
    )
    if connection_status is None:
        # The user deleted the key but left the assignment.
        return _platform_default()
    api_key = await connections_service.get_decrypted_key(
        db, user_id=user_id, provider=assignment.provider
    )
    if not api_key:
        # Present but marked invalid: keep failing until the user fixes it.
        raise _rejected(assignment.provider)
    inner = build_llm_provider(
        provider=assignment.provider, api_key=api_key, model=assignment.model
    )
    wrapped = _UserKeyProvider(
        inner,
        db=db,
        user_id=user_id,
        provider=assignment.provider,
        model=assignment.model,
    )
    return ResolvedLLM(provider=wrapped, owns_client=True)


def _platform_default() -> ResolvedLLM:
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
