"""The one interface every model call goes through. Nodes and services call
this, never a provider SDK directly."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional, TypeVar

from pydantic import BaseModel

from app.core.errors import AppError

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class LLMError(AppError):
    """Base for every provider failure. Callers that don't care which kind of
    failure it was catch this one."""

    code = "llm_failed"
    status_code = 502

    def __init__(self, message: str, *, details: Optional[dict[str, Any]] = None) -> None:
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


class BaseLLMProvider(ABC):
    @abstractmethod
    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        """Return a model instance of `schema`, validated. Raises an LLMError
        subclass if the provider fails, truncates, or never returns output
        matching the schema."""
