"""The one interface every model call goes through. Nodes and services call
this, never a provider SDK directly."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional, TypeVar

from pydantic import BaseModel

from app.core.errors import AppError

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class LLMError(AppError):
    def __init__(self, message: str, *, details: Optional[dict[str, Any]] = None) -> None:
        super().__init__("llm_failed", message, status_code=502, details=details)


class BaseLLMProvider(ABC):
    @abstractmethod
    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        """Return a model instance of `schema`, validated. Raises LLMError if
        the provider fails or never returns output matching the schema."""
