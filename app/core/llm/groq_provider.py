"""BaseLLMProvider backed by Groq's async client."""

from __future__ import annotations

import json
import logging

import groq
from groq import AsyncGroq
from pydantic import ValidationError
from tenacity import (
    RetryError,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.llm.base import BaseLLMProvider, LLMError, SchemaT
from app.core.settings import settings

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3

_SYSTEM_PROMPT = (
    "You extract structured data. Reply with a single JSON object matching "
    "this JSON Schema and nothing else. Omit any field you cannot find in "
    "the input rather than inventing a value.\n\n{schema}"
)


class _MalformedResponse(Exception):
    """The call succeeded but returned nothing usable. Retryable, unlike a
    schema mismatch of the caller's own making."""


class GroqProvider(BaseLLMProvider):
    def __init__(self, *, model: str | None = None, client: AsyncGroq | None = None) -> None:
        self._model = model or settings.groq_model
        self._client = client or self._build_client()

    @staticmethod
    def _build_client() -> AsyncGroq:
        if not settings.groq_api_key:
            raise LLMError("GROQ_API_KEY is not set")
        return AsyncGroq(api_key=settings.groq_api_key)

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        try:
            return await self._complete_and_validate(prompt, schema)
        except RetryError as exc:
            logger.error(
                "groq structured generation failed after %s attempts for %s",
                MAX_ATTEMPTS,
                schema.__name__,
            )
            raise LLMError(
                f"Model did not return valid {schema.__name__} output",
                details={"attempts": MAX_ATTEMPTS},
            ) from exc

    @retry(
        stop=stop_after_attempt(MAX_ATTEMPTS),
        wait=wait_exponential(multiplier=0.5, max=8),
        # model_validate_json raises ValidationError for malformed JSON too,
        # so that one type covers both bad syntax and a bad shape.
        retry=retry_if_exception_type((groq.APIError, ValidationError, _MalformedResponse)),
    )
    async def _complete_and_validate(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        completion = await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {
                    "role": "system",
                    "content": _SYSTEM_PROMPT.format(
                        schema=json.dumps(schema.model_json_schema())
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            # json_object, not json_schema: strict mode isn't supported on
            # every Groq-hosted model and rejects the optional fields this
            # project's extraction schemas rely on.
            response_format={"type": "json_object"},
        )

        if not completion.choices or not completion.choices[0].message.content:
            raise _MalformedResponse("empty completion")

        return schema.model_validate_json(completion.choices[0].message.content)
