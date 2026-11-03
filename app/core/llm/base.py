"""The one interface every model call goes through. Nodes and services call
this, never a provider SDK directly."""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel

from app.core.errors import AppError

SchemaT = TypeVar("SchemaT", bound=BaseModel)


@dataclass(frozen=True)
class LLMUsage:
    """Safe accounting returned by a provider, never prompt or response text."""

    provider: str
    model: str
    key_source: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int


@dataclass(frozen=True)
class LLMStructuredResult:
    value: SchemaT
    usage: LLMUsage | None


class LLMError(AppError):
    """Base for every provider failure. Callers that don't care which kind of
    failure it was catch this one."""

    code = "llm_failed"
    status_code = 502

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(self.code, message, status_code=self.status_code, details=details)


class LLMAuthenticationError(LLMError):
    code = "llm_authentication_failed"
    status_code = 500


class LLMRateLimitError(LLMError):
    code = "llm_rate_limited"
    status_code = 429


class LLMTimeoutError(LLMError):
    code = "llm_timeout"
    status_code = 504


class LLMIncompleteResponseError(LLMError):
    """The model stopped because it hit the output limit. The text may parse
    and may even validate, which is exactly why this is its own error: a
    truncated extraction is silently wrong, not obviously broken."""

    code = "llm_incomplete_response"
    status_code = 502


class LLMInvalidResponseError(LLMError):
    """Output that isn't the JSON the schema asked for."""

    code = "llm_invalid_response"
    status_code = 502


class LLMBadRequestError(LLMError):
    """The provider refused the request itself (bad model, bad parameter).
    Same code and status as LLMError so the platform path is unchanged."""


class LLMUserKeyRejectedError(LLMError):
    """The user's own key was rejected, now or on an earlier call. Never
    falls back to the platform key: the user opted into their own bill."""

    code = "llm_user_key_rejected"
    status_code = 400


class LLMUserKeyRateLimitedError(LLMError):
    """The user's own key hit its rate limit or quota. The key still works,
    so it isn't marked invalid."""

    code = "llm_user_key_rate_limited"
    status_code = 429


class LLMUserRequestRejectedError(LLMError):
    """The user's key was accepted but the request wasn't, usually a model
    name that key can't reach."""

    code = "llm_user_request_rejected"
    status_code = 400


class BaseLLMProvider(ABC):
    @property
    def usage_identity(self) -> tuple[str, str, str] | None:
        """Provider/model/key source for a failed attempt, if it is known.

        The successful response carries measured usage. Failures usually do
        not, but still need a safe accounting row without inspecting prompts
        or provider exception text.
        """
        return None

    @abstractmethod
    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        """Return a model instance of `schema`, validated. Raises an LLMError
        subclass if the provider fails, truncates, or never returns output
        matching the schema."""

    async def generate_structured_with_usage(
        self, prompt: str, schema: type[SchemaT]
    ) -> LLMStructuredResult:
        """Return a result plus provider accounting when the provider exposes it.

        The compatibility default keeps test doubles and non-billable
        implementations valid. Real platform providers override it.
        """
        return LLMStructuredResult(value=await self.generate_structured(prompt, schema), usage=None)

    async def aclose(self) -> None:  # noqa: B027
        """Release a per-request SDK client. No-op for the shared platform
        singleton, which lives for the process; overridden where a provider
        built for one user's key owns its own client."""


async def aclose_client(client: Any) -> None:
    """Close an SDK client if it exposes a close method, awaiting it when the
    close is itself async. Best effort: a client with no close is left to
    normal garbage collection."""
    close = getattr(client, "aclose", None) or getattr(client, "close", None)
    if close is None:
        return
    result = close()
    if inspect.isawaitable(result):
        await result
