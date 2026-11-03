"""The shared flow every chat-completions-style provider follows.

Groq, ModelScope, and OpenAI all speak the same shape of API: send a prompt,
get back a choice with a finish reason and a message, and their SDKs raise
the same family of errors under different class names (all three are built
by the same SDK generator, Stainless, so `openai.RateLimitError`,
`groq.RateLimitError`, and so on line up one to one).

ChatCompletionProvider holds everything that follows from that shared
shape: the retry loop, the truncation guard, the retry-after-aware wait,
schema validation, error mapping, and usage logging. A concrete provider
only supplies its own SDK's client and its own SDK's exception classes
(SdkErrorTypes), plus, rarely, one extra keyword argument its SDK needs
that the others don't (ModelScopeProvider's `extra_body`, for the
reasoning toggle).
"""

from __future__ import annotations

import json
import logging
import time
from abc import abstractmethod
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.llm.base import (
    BaseLLMProvider,
    LLMAuthenticationError,
    LLMBadRequestError,
    LLMError,
    LLMIncompleteResponseError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMStructuredResult,
    LLMTimeoutError,
    LLMUsage,
    SchemaT,
    aclose_client,
)

usage_logger = logging.getLogger("app.llm.usage")

MAX_ATTEMPTS = 3
# The longest we'll ever wait between retries, even if a provider asks for
# more (see _wait_before_retry). This call runs inside a live request
# someone is waiting on, so a long wait is worse than just failing.
MAX_WAIT_SECONDS = 8.0

_SYSTEM_PROMPT = (
    "Extract structured data as a single JSON object matching this schema. "
    "Output only the JSON, nothing else. Omit fields missing from the "
    "input rather than inventing values.\n\n{schema}"
)

_FALLBACK_WAIT = wait_exponential(multiplier=0.5, max=MAX_WAIT_SECONDS)


@dataclass(frozen=True)
class SdkErrorTypes:
    """One SDK's own exception classes, bundled up so the shared retry and
    error-mapping logic below can be written once and driven by whichever
    provider is actually running. Every field here is a real exception class
    (or tuple of classes) from that provider's own SDK, e.g. `openai.*` for
    OpenAIProvider, `groq.*` for GroqProvider."""

    # Anything else the SDK raises: a defect in the request (bad model, bad
    # parameter) that the same request will hit again, so it isn't retried.
    base: type[Exception]
    # Connection drops, timeouts, rate limits, and 5xx: retried.
    transient: tuple[type[Exception], ...]
    rate_limit: type[Exception]
    timeout: type[Exception]
    authentication: tuple[type[Exception], ...]
    bad_request: tuple[type[Exception], ...]


class ChatCompletionProvider(BaseLLMProvider):
    def __init__(
        self,
        *,
        provider_name: str,
        model: str,
        client: Any,
        max_output_tokens: int,
        sdk_errors: SdkErrorTypes,
    ) -> None:
        self._provider_name = provider_name
        self._model = model
        self._client = client
        self._max_output_tokens = max_output_tokens
        self._sdk_errors = sdk_errors

    @property
    def usage_identity(self) -> tuple[str, str, str]:
        return self._provider_name, self._model, "platform"

    def _extra_create_kwargs(self) -> dict[str, Any]:
        """Extra keyword arguments only one provider's SDK needs on every
        completion call. Empty for everyone except ModelScope, which adds
        `extra_body` for the reasoning toggle."""
        return {}

    def _extra_usage_fields(self) -> dict[str, Any]:
        """Extra fields only one provider wants in its usage log line.
        Empty for everyone except ModelScope."""
        return {}

    async def _create_completion(self, prompt: str, schema: type[SchemaT]) -> Any:
        return await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT.format(schema=_schema_json(schema))},
                {"role": "user", "content": prompt},
            ],
            max_tokens=self._max_output_tokens,
            # json_object, not the stricter json_schema mode. Measured on a
            # real two-page resume against ModelScope's model, strict mode
            # silently dropped most of the extraction (skills 48 to 0,
            # education and projects 1 to 0) rather than failing outright.
            # json_object plus the schema described in the prompt gets the
            # full extraction; Pydantic validation below is what actually
            # enforces the shape, not the response mode. See
            # project-overview.md, "The LLM provider layer," for the reading
            # on OpenAI's own strict mode, which hasn't been separately
            # measured yet.
            response_format={"type": "json_object"},
            **self._extra_create_kwargs(),
        )

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        return (await self.generate_structured_with_usage(prompt, schema)).value

    async def generate_structured_with_usage(
        self, prompt: str, schema: type[SchemaT]
    ) -> LLMStructuredResult:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(MAX_ATTEMPTS),
            wait=self._wait_before_retry,
            # LLMIncompleteResponseError is deliberately absent: the output
            # limit is already explicit, so re-sending the identical request
            # just spends the same tokens to hit the same ceiling.
            retry=retry_if_exception_type(self._sdk_errors.transient + (LLMInvalidResponseError,)),
        )
        try:
            async for attempt in retrying:
                with attempt:
                    return await self._complete_and_validate(prompt, schema)
        except RetryError as exc:
            raise self._as_llm_error(exc.last_attempt.exception(), MAX_ATTEMPTS) from exc
        except LLMError:
            raise
        except self._sdk_errors.base as exc:
            raise self._as_llm_error(exc, 1) from exc
        # AsyncRetrying always either returns or raises RetryError above;
        # this line only exists to satisfy the type checker.
        raise AssertionError("unreachable")

    async def _complete_and_validate(
        self, prompt: str, schema: type[SchemaT]
    ) -> LLMStructuredResult:
        started = time.perf_counter()
        completion = await self._create_completion(prompt, schema)
        latency_ms = (time.perf_counter() - started) * 1000

        finish_reason = _finish_reason(completion)
        self._log_usage(completion, schema, finish_reason, latency_ms)

        # Checked before parsing: a truncated object is often still valid
        # JSON, and every field on the extraction schemas is optional, so
        # neither json.loads nor Pydantic would notice the missing half.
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
            return LLMStructuredResult(
                value=schema.model_validate_json(content),
                usage=LLMUsage(
                    provider=self._provider_name,
                    model=self._model,
                    key_source="platform",
                    input_tokens=getattr(getattr(completion, "usage", None), "prompt_tokens", None),
                    output_tokens=getattr(
                        getattr(completion, "usage", None), "completion_tokens", None
                    ),
                    latency_ms=round(latency_ms),
                ),
            )
        # model_validate_json raises ValidationError for malformed JSON too,
        # so this covers both bad syntax and a bad shape. Retried, unlike a
        # truncation: both are a bad sample, and the next one may be fine.
        except ValidationError as exc:
            raise LLMInvalidResponseError(
                f"Model output did not validate as {schema.__name__}"
            ) from exc

    def _wait_before_retry(self, retry_state: RetryCallState) -> float:
        """How long to sleep before the next attempt.

        When a provider says "you're being rate limited," its response
        usually says exactly how many seconds to wait before trying again
        (the Retry-After header on the 429). That's a real number from the
        provider itself, more useful than guessing with a fixed doubling
        pattern. Still capped at MAX_WAIT_SECONDS, since this call is
        blocking someone's request.

        For every other kind of failure (a dropped connection, a timeout, a
        500), there's no such number to read, so this falls back to the same
        doubling-wait pattern every provider used before this existed.
        """
        exception = retry_state.outcome.exception() if retry_state.outcome else None
        retry_after = _retry_after_seconds(exception, self._sdk_errors.rate_limit)
        if retry_after is not None:
            return min(retry_after, MAX_WAIT_SECONDS)
        return _FALLBACK_WAIT(retry_state)

    def _log_usage(
        self,
        completion: Any,
        schema: type[SchemaT],
        finish_reason: str | None,
        latency_ms: float,
    ) -> None:
        fields: dict[str, Any] = {
            "provider": self._provider_name,
            "model": self._model,
            "schema": schema.__name__,
            "finish_reason": finish_reason,
            "latency_ms": round(latency_ms, 2),
            "max_output_tokens": self._max_output_tokens,
        }
        fields.update(self._extra_usage_fields())
        fields.update(_usage_fields(completion))
        usage_logger.info("llm call", extra={"extra_fields": fields})

    def _as_llm_error(self, exc: BaseException | None, attempts: int) -> LLMError:
        details = {"attempts": attempts}
        errors = self._sdk_errors
        if isinstance(exc, LLMError):
            return exc
        if isinstance(exc, errors.timeout):
            return LLMTimeoutError("Model call timed out", details=details)
        if isinstance(exc, errors.rate_limit):
            return LLMRateLimitError("Model provider rate limit reached", details=details)
        if isinstance(exc, errors.authentication):
            return LLMAuthenticationError("Model provider rejected the credential")
        if isinstance(exc, errors.bad_request):
            return LLMBadRequestError(
                "Model provider rejected the request",
                details={"status_code": getattr(exc, "status_code", None)},
            )
        return LLMError("Model call failed", details=details)

    @staticmethod
    @abstractmethod
    def _build_client(api_key: str | None = None) -> Any:
        """Construct this provider's SDK client, using `api_key` when given
        and the configured platform key otherwise. Must raise
        LLMAuthenticationError if no key is available, and must disable the
        SDK's own built-in retries (max_retries=0): tenacity, driven from
        this class, is the only retry layer this project uses. A second,
        hidden retry loop underneath it turns one tenacity attempt into
        several real requests without anything here knowing it happened."""

    async def aclose(self) -> None:
        await aclose_client(self._client)


# completion objects come from three different SDKs (openai's, groq's,
# ModelScope going through openai's), each with its own concrete type, but
# all three share this exact shape. No shared type exists to name here
# without inventing one for its own sake, so this stays duck-typed.


def _schema_json(schema: type[SchemaT]) -> str:
    return json.dumps(schema.model_json_schema())


def _finish_reason(completion: Any) -> str | None:
    if not completion.choices:
        return None
    return completion.choices[0].finish_reason


def _content(completion: Any) -> str | None:
    if not completion.choices:
        return None
    content = completion.choices[0].message.content
    return content.strip() if content and content.strip() else None


def _usage_fields(completion: Any) -> dict[str, Any]:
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


def _retry_after_seconds(
    exception: BaseException | None, rate_limit_error: type[Exception]
) -> float | None:
    if not isinstance(exception, rate_limit_error):
        return None
    response = getattr(exception, "response", None)
    header = response.headers.get("retry-after") if response is not None else None
    if header is None:
        return None
    try:
        return float(header)
    except ValueError:
        return None
