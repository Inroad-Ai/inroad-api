"""BaseLLMProvider backed by Anthropic's Claude, via the anthropic SDK.

A different situation than Gemini. Claude's SDK is built by the same
generator OpenAI's and Groq's are (Stainless), so its errors are the exact
same shape, RateLimitError, AuthenticationError, APITimeoutError, and so
on, each its own class, exactly like ChatCompletionProvider already
assumes, and it retries on its own by default too, the same bug fixed for
the other three applies here as well. What doesn't match is the answer
shape: there's no `.choices`, an answer is a list of content blocks under
`.content`, the stop reason (`stop_reason`) lives on the message directly
rather than nested under a choice, and the system prompt is its own
top-level parameter instead of a message in the list. Sharing the error
handling but not the response handling isn't a shape ChatCompletionProvider
was built to express, and only one provider needs it so far, so this stays
its own file rather than growing that class's hooks for a single user.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import anthropic
from anthropic.types import Message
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
    LLMError,
    LLMIncompleteResponseError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMStructuredResult,
    LLMTimeoutError,
    LLMUsage,
    SchemaT,
)
from app.core.llm.chat_completion_provider import MAX_ATTEMPTS, MAX_WAIT_SECONDS
from app.core.settings import settings

usage_logger = logging.getLogger("app.llm.usage")

# Same reasoning as the other providers: connection failures, timeouts,
# rate limits, and 5xx are worth a second try; a bad key or a bad request
# will fail the exact same way again.
TRANSIENT_ERRORS = (
    anthropic.APIConnectionError,
    anthropic.APITimeoutError,
    anthropic.RateLimitError,
    anthropic.InternalServerError,
)

_SYSTEM_PROMPT = (
    "Extract structured data as a single JSON object matching this schema. "
    "Output only the JSON, nothing else. Omit fields missing from the "
    "input rather than inventing values.\n\n{schema}"
)

_FALLBACK_WAIT = wait_exponential(multiplier=0.5, max=MAX_WAIT_SECONDS)


class ClaudeProvider(BaseLLMProvider):
    def __init__(
        self,
        *,
        model: str | None = None,
        client: anthropic.AsyncAnthropic | None = None,
        max_output_tokens: int | None = None,
    ) -> None:
        self._model = model or settings.claude_model
        self._max_output_tokens = max_output_tokens or settings.llm_max_output_tokens
        self._client = client or self._build_client()

    @property
    def usage_identity(self) -> tuple[str, str, str]:
        return "claude", self._model, "platform"

    @staticmethod
    def _build_client() -> anthropic.AsyncAnthropic:
        if not settings.claude_api_key:
            raise LLMAuthenticationError("CLAUDE_API_KEY is not set")
        # The SDK retries transient errors internally by default (max_retries
        # defaults to 2), invisibly to the tenacity retry this class already
        # wraps every call in. Same bug as OpenAI, ModelScope, and Groq had.
        # Tenacity is the one retry layer this project uses.
        return anthropic.AsyncAnthropic(
            api_key=settings.claude_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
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
            retry=retry_if_exception_type(TRANSIENT_ERRORS + (LLMInvalidResponseError,)),
        )
        try:
            async for attempt in retrying:
                with attempt:
                    return await self._complete_and_validate(prompt, schema)
        except RetryError as exc:
            raise self._as_llm_error(exc.last_attempt.exception(), MAX_ATTEMPTS) from exc
        except LLMError:
            raise
        except anthropic.AnthropicError as exc:
            raise self._as_llm_error(exc, 1) from exc
        # AsyncRetrying always either returns or raises RetryError above;
        # this line only exists to satisfy the type checker.
        raise AssertionError("unreachable")

    async def _complete_and_validate(
        self, prompt: str, schema: type[SchemaT]
    ) -> LLMStructuredResult:
        started = time.perf_counter()
        message = await self._client.messages.create(
            model=self._model,
            max_tokens=self._max_output_tokens,
            system=_SYSTEM_PROMPT.format(schema=_schema_json(schema)),
            messages=[{"role": "user", "content": prompt}],
            # No response_format/json-mode equivalent exists here the way it
            # does for the other three - Claude's real structured-output
            # feature is output_config's json_schema mode, a separate,
            # first-party mechanism that hasn't been measured against these
            # schemas yet (see project-overview.md). Plain prompting plus
            # Pydantic validation below is the same choice already made for
            # the other providers, kept consistent rather than assumed safe
            # to switch.
        )
        latency_ms = (time.perf_counter() - started) * 1000

        stop_reason = message.stop_reason
        self._log_usage(message, schema, stop_reason, latency_ms)

        # Checked before parsing, same reasoning as every other provider: a
        # truncated object is often still valid JSON, and every field on the
        # extraction schemas is optional, so nothing downstream would
        # otherwise notice the missing half.
        if stop_reason == "max_tokens":
            raise LLMIncompleteResponseError(
                f"Model hit the {self._max_output_tokens} token output limit before "
                f"finishing the {schema.__name__} object",
                details={"max_output_tokens": self._max_output_tokens},
            )

        content = _content(message)
        if not content:
            raise LLMInvalidResponseError("Model returned an empty completion")

        try:
            return LLMStructuredResult(
                value=schema.model_validate_json(content),
                usage=LLMUsage(
                    provider="claude",
                    model=self._model,
                    key_source="platform",
                    input_tokens=message.usage.input_tokens,
                    output_tokens=message.usage.output_tokens,
                    latency_ms=round(latency_ms),
                ),
            )
        except ValidationError as exc:
            raise LLMInvalidResponseError(
                f"Model output did not validate as {schema.__name__}"
            ) from exc

    def _wait_before_retry(self, retry_state: RetryCallState) -> float:
        """How long to sleep before the next attempt. Same reasoning as the
        other providers: a 429 tells us how long to wait in its Retry-After
        header, so use that instead of guessing, capped at MAX_WAIT_SECONDS
        since this call is blocking someone's request. Anything else falls
        back to the same doubling-wait pattern."""
        exception = retry_state.outcome.exception() if retry_state.outcome else None
        retry_after = _retry_after_seconds(exception)
        if retry_after is not None:
            return min(retry_after, MAX_WAIT_SECONDS)
        return _FALLBACK_WAIT(retry_state)

    def _log_usage(
        self,
        message: Message,
        schema: type[SchemaT],
        stop_reason: str | None,
        latency_ms: float,
    ) -> None:
        usage = message.usage
        fields: dict[str, Any] = {
            "provider": "claude",
            "model": self._model,
            "schema": schema.__name__,
            "finish_reason": stop_reason,
            "latency_ms": round(latency_ms, 2),
            "max_output_tokens": self._max_output_tokens,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            # Anthropic doesn't report a combined total the way the other
            # providers do, so it's computed here for a consistent log shape.
            "total_tokens": usage.input_tokens + usage.output_tokens,
        }
        usage_logger.info("llm call", extra={"extra_fields": fields})

    @staticmethod
    def _as_llm_error(exc: BaseException | None, attempts: int) -> LLMError:
        details = {"attempts": attempts}
        if isinstance(exc, LLMError):
            return exc
        if isinstance(exc, anthropic.APITimeoutError):
            return LLMTimeoutError("Model call timed out", details=details)
        if isinstance(exc, anthropic.RateLimitError):
            return LLMRateLimitError("Model provider rate limit reached", details=details)
        if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
            return LLMAuthenticationError("Model provider rejected the credential")
        if isinstance(exc, (anthropic.BadRequestError, anthropic.NotFoundError)):
            return LLMError(
                "Model provider rejected the request",
                details={"status_code": exc.status_code},
            )
        return LLMError("Model call failed", details=details)


def _schema_json(schema: type[SchemaT]) -> str:
    return json.dumps(schema.model_json_schema())


def _content(message: Message) -> str | None:
    # An answer can come back split across several text blocks - reading
    # only the first one risks reading an empty or irrelevant block and
    # reporting no answer when a real one exists further down the list.
    texts = [block.text for block in message.content if block.type == "text" and block.text]
    joined = "".join(texts).strip()
    return joined or None


def _retry_after_seconds(exception: BaseException | None) -> float | None:
    if not isinstance(exception, anthropic.RateLimitError):
        return None
    response = getattr(exception, "response", None)
    header = response.headers.get("retry-after") if response is not None else None
    if header is None:
        return None
    try:
        return float(header)
    except ValueError:
        return None
