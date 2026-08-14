"""BaseLLMProvider backed by ModelScope's OpenAI-compatible API-Inference
endpoint."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

import openai
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion
from pydantic import ValidationError
from tenacity import (
    RetryError,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.llm.base import (
    BaseLLMProvider,
    LLMAuthenticationError,
    LLMError,
    LLMIncompleteResponseError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
    SchemaT,
)
from app.core.settings import settings

logger = logging.getLogger(__name__)
usage_logger = logging.getLogger("app.llm.usage")

MAX_ATTEMPTS = 3

# Everything else the SDK raises is a defect in the request (bad model, bad
# parameter, bad credential) that the same request will hit again.
TRANSIENT_ERRORS = (
    openai.APIConnectionError,
    openai.APITimeoutError,
    openai.RateLimitError,
    openai.InternalServerError,
)

_SYSTEM_PROMPT = (
    "You extract structured data. Reply with a single JSON object matching "
    "this JSON Schema and nothing else. Omit any field you cannot find in "
    "the input rather than inventing a value.\n\n{schema}"
)


class ModelScopeProvider(BaseLLMProvider):
    def __init__(
        self,
        *,
        model: str | None = None,
        client: AsyncOpenAI | None = None,
        max_output_tokens: int | None = None,
        disable_thinking: bool | None = None,
    ) -> None:
        self._model = model or settings.modelscope_model
        self._max_output_tokens = max_output_tokens or settings.llm_max_output_tokens
        if disable_thinking is None:
            disable_thinking = settings.modelscope_disable_thinking
        # Omitted entirely rather than sent as true: a gateway that rejects
        # unknown fields would then fail every call, and BadRequestError is
        # deliberately not retryable.
        self._extra_body = {"enable_thinking": False} if disable_thinking else None
        self._client = client or self._build_client()

    @staticmethod
    def _build_client() -> AsyncOpenAI:
        if not settings.modelscope_api_key:
            raise LLMAuthenticationError("MODELSCOPE_API_KEY is not set")
        return AsyncOpenAI(
            api_key=settings.modelscope_api_key,
            base_url=settings.modelscope_base_url,
            timeout=settings.llm_timeout_seconds,
        )

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        try:
            return await self._complete_and_validate(prompt, schema)
        except RetryError as exc:
            raise self._as_llm_error(exc.last_attempt.exception(), MAX_ATTEMPTS) from exc
        except LLMError:
            raise
        except openai.OpenAIError as exc:
            raise self._as_llm_error(exc, 1) from exc

    @retry(
        stop=stop_after_attempt(MAX_ATTEMPTS),
        wait=wait_exponential(multiplier=0.5, max=8),
        # LLMIncompleteResponseError is deliberately absent: the output limit
        # is already explicit, so re-sending the identical request just spends
        # the same tokens to hit the same ceiling.
        retry=retry_if_exception_type(TRANSIENT_ERRORS + (LLMInvalidResponseError,)),
    )
    async def _complete_and_validate(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        started = time.perf_counter()
        completion = await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT.format(schema=_schema_json(schema))},
                {"role": "user", "content": prompt},
            ],
            max_tokens=self._max_output_tokens,
            # json_object, not json_schema. ModelScope accepts both, but strict
            # json_schema measurably degrades extraction on this model: on a
            # real two-page resume it returned 292 output tokens against
            # json_object's 1550, dropping skills, education and projects
            # entirely. See project-overview.md phase 13.
            response_format={"type": "json_object"},
            extra_body=self._extra_body,
        )
        latency_ms = (time.perf_counter() - started) * 1000

        finish_reason = _finish_reason(completion)
        self._log_usage(completion, schema, finish_reason, latency_ms)

        if finish_reason == "length":
            raise LLMIncompleteResponseError(
                f"Model hit the {self._max_output_tokens} token output limit before "
                f"finishing the {schema.__name__} object",
                details={"max_output_tokens": self._max_output_tokens},
            )

        content = _content(completion)
        if not content:
            raise LLMInvalidResponseError("Model returned an empty completion")

        try:
            return schema.model_validate_json(content)
        # model_validate_json raises ValidationError for malformed JSON too, so
        # this covers both bad syntax and a bad shape. Retried, unlike a
        # truncation: both are a bad sample, and the next one may be fine.
        except ValidationError as exc:
            raise LLMInvalidResponseError(
                f"Model output did not validate as {schema.__name__}"
            ) from exc

    def _log_usage(
        self,
        completion: ChatCompletion,
        schema: type[SchemaT],
        finish_reason: str | None,
        latency_ms: float,
    ) -> None:
        fields: dict[str, Any] = {
            "provider": "modelscope",
            "model": self._model,
            "schema": schema.__name__,
            "finish_reason": finish_reason,
            "latency_ms": round(latency_ms, 2),
            "max_output_tokens": self._max_output_tokens,
            "thinking_disabled": self._extra_body is not None,
        }
        fields.update(_usage_fields(completion))
        usage_logger.info("llm call", extra={"extra_fields": fields})

    @staticmethod
    def _as_llm_error(exc: BaseException | None, attempts: int) -> LLMError:
        details = {"attempts": attempts}
        if isinstance(exc, LLMError):
            return exc
        if isinstance(exc, openai.APITimeoutError):
            return LLMTimeoutError("Model call timed out", details=details)
        if isinstance(exc, openai.RateLimitError):
            return LLMRateLimitError("Model provider rate limit reached", details=details)
        if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
            return LLMAuthenticationError("Model provider rejected the credential")
        if isinstance(exc, (openai.BadRequestError, openai.NotFoundError)):
            return LLMError(
                "Model provider rejected the request",
                details={"status_code": exc.status_code},
            )
        return LLMError("Model call failed", details=details)


def _schema_json(schema: type[SchemaT]) -> str:
    return json.dumps(schema.model_json_schema())


def _finish_reason(completion: ChatCompletion) -> str | None:
    if not completion.choices:
        return None
    return completion.choices[0].finish_reason


def _content(completion: ChatCompletion) -> Optional[str]:
    if not completion.choices:
        return None
    content = completion.choices[0].message.content
    return content.strip() if content and content.strip() else None


def _usage_fields(completion: ChatCompletion) -> dict[str, Any]:
    usage = getattr(completion, "usage", None)
    if usage is None:
        return {}
    fields: dict[str, Any] = {
        "input_tokens": getattr(usage, "prompt_tokens", None),
        "output_tokens": getattr(usage, "completion_tokens", None),
        "total_tokens": getattr(usage, "total_tokens", None),
    }
    details = getattr(usage, "completion_tokens_details", None)
    reasoning_tokens = getattr(details, "reasoning_tokens", None) if details else None
    if reasoning_tokens is not None:
        fields["reasoning_tokens"] = reasoning_tokens
    return fields
