"""BaseLLMProvider backed by Google's Gemini API, via the google-genai SDK.

Doesn't share ChatCompletionProvider the way Groq, ModelScope, and OpenAI
do. Those three all speak the same shape underneath (a "choice" with a
finish reason and a message, and a family of distinctly-typed exceptions -
RateLimitError, AuthenticationError, and so on). Gemini doesn't: answers
come back as "candidates" with an enum finish reason instead of a string,
and every failure raises the same one exception type with an HTTP status
code attached, rather than a different exception class per kind of
failure. Forcing that into the shared shape would cost more than it saves,
so this provider is self-contained instead. Same ideas throughout, though:
wait and retry on real failures, refuse a cut-off answer, map a failure
onto one of the five shared error types, log what happened.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx
from google import genai
from google.genai import errors, types
from pydantic import ValidationError
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    RetryError,
    retry_if_exception,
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
from app.core.llm.chat_completion_provider import MAX_ATTEMPTS, MAX_WAIT_SECONDS
from app.core.settings import settings

usage_logger = logging.getLogger("app.llm.usage")

# HTTP statuses worth retrying: connection-ish failures and rate limits are
# the ones a second try can plausibly fix. A 400 or a 404 will fail the
# exact same way again.
_TRANSIENT_STATUS_CODES = frozenset({408, 409, 429, 500, 502, 503, 504})

_SYSTEM_PROMPT = (
    "Extract structured data as a single JSON object matching this schema. "
    "Output only the JSON, nothing else. Omit fields missing from the "
    "input rather than inventing values.\n\n{schema}"
)

_FALLBACK_WAIT = wait_exponential(multiplier=0.5, max=MAX_WAIT_SECONDS)


class GeminiProvider(BaseLLMProvider):
    def __init__(
        self,
        *,
        model: str | None = None,
        client: genai.Client | None = None,
        max_output_tokens: int | None = None,
        api_key: str | None = None,
    ) -> None:
        self._model = model or settings.gemini_model
        self._max_output_tokens = max_output_tokens or settings.llm_max_output_tokens
        self._client = client or self._build_client(api_key)

    @property
    def usage_identity(self) -> tuple[str, str, str]:
        return "gemini", self._model, "platform"

    @staticmethod
    def _build_client(api_key: str | None = None) -> genai.Client:
        key = api_key or settings.gemini_api_key
        if not key:
            raise LLMAuthenticationError("GEMINI_API_KEY is not set")
        # google-genai does not retry anything on its own unless told to
        # (unlike the OpenAI-family SDKs, whose default is to retry).
        # retry_options is left unset here on purpose, so there's nothing to
        # turn off: tenacity below is already the only retry layer.
        return genai.Client(
            api_key=key,
            http_options=types.HttpOptions(timeout=int(settings.llm_timeout_seconds * 1000)),
        )

    async def aclose(self) -> None:
        await aclose_client(self._client)

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        return (await self.generate_structured_with_usage(prompt, schema)).value

    async def generate_structured_with_usage(
        self, prompt: str, schema: type[SchemaT]
    ) -> LLMStructuredResult:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(MAX_ATTEMPTS),
            wait=self._wait_before_retry,
            retry=retry_if_exception(_is_retryable),
        )
        try:
            async for attempt in retrying:
                with attempt:
                    return await self._complete_and_validate(prompt, schema)
        except RetryError as exc:
            raise self._as_llm_error(exc.last_attempt.exception(), MAX_ATTEMPTS) from exc
        except LLMError:
            raise
        except (errors.APIError, httpx.TimeoutException, httpx.ConnectError) as exc:
            raise self._as_llm_error(exc, 1) from exc
        # AsyncRetrying always either returns or raises RetryError above;
        # this line only exists to satisfy the type checker.
        raise AssertionError("unreachable")

    async def _complete_and_validate(
        self, prompt: str, schema: type[SchemaT]
    ) -> LLMStructuredResult:
        started = time.perf_counter()
        response = await self._client.aio.models.generate_content(
            model=self._model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=_SYSTEM_PROMPT.format(schema=_schema_json(schema)),
                max_output_tokens=self._max_output_tokens,
                # The JSON-mime-type mode, not response_schema's stricter,
                # schema-enforced generation. Matches the choice already
                # made for Groq, ModelScope, and OpenAI: a stricter mode
                # measurably dropped fields on one of those providers, and
                # Gemini's own response_schema mode hasn't been separately
                # tested against that same regression yet. Worth testing,
                # not assumed either way, see project-overview.md.
                response_mime_type="application/json",
                # This provider never passes tools, so there is nothing to
                # auto-call, but the SDK turns automatic function calling on
                # by default regardless and logs about it on every request.
                # Off, explicitly, rather than relying on the accident that
                # it has nothing to do.
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            ),
        )
        latency_ms = (time.perf_counter() - started) * 1000

        finish_reason = _finish_reason(response)
        self._log_usage(response, schema, finish_reason, latency_ms)

        # Checked before parsing, same reasoning as every other provider:
        # a truncated object is often still valid JSON, and every field on
        # the extraction schemas is optional, so nothing downstream would
        # otherwise notice the missing half.
        if finish_reason == types.FinishReason.MAX_TOKENS:
            raise LLMIncompleteResponseError(
                f"Model hit the {self._max_output_tokens} token output limit before "
                f"finishing the {schema.__name__} object",
                details={"max_output_tokens": self._max_output_tokens},
            )

        content = _content(response)
        if not content:
            raise LLMInvalidResponseError("Model returned an empty completion")

        try:
            usage = response.usage_metadata
            return LLMStructuredResult(
                value=schema.model_validate_json(content),
                usage=LLMUsage(
                    provider="gemini",
                    model=self._model,
                    key_source="platform",
                    input_tokens=usage.prompt_token_count if usage else None,
                    output_tokens=usage.candidates_token_count if usage else None,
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
        response: types.GenerateContentResponse,
        schema: type[SchemaT],
        finish_reason: types.FinishReason | None,
        latency_ms: float,
    ) -> None:
        fields: dict[str, Any] = {
            "provider": "gemini",
            "model": self._model,
            "schema": schema.__name__,
            "finish_reason": finish_reason.value if finish_reason else None,
            "latency_ms": round(latency_ms, 2),
            "max_output_tokens": self._max_output_tokens,
        }
        fields.update(_usage_fields(response))
        usage_logger.info("llm call", extra={"extra_fields": fields})

    @staticmethod
    def _as_llm_error(exc: BaseException | None, attempts: int) -> LLMError:
        details = {"attempts": attempts}
        if isinstance(exc, LLMError):
            return exc
        if isinstance(exc, httpx.TimeoutException):
            return LLMTimeoutError("Model call timed out", details=details)
        if isinstance(exc, errors.APIError):
            if exc.code == 429:
                return LLMRateLimitError("Model provider rate limit reached", details=details)
            # Google's API has been observed returning 400 for a bad or
            # missing key rather than 401 in some cases, not just 401/403,
            # so this may not catch every bad-credential case. Narrowed to
            # what's actually confirmed rather than guessed.
            if exc.code in (401, 403):
                return LLMAuthenticationError("Model provider rejected the credential")
            return LLMBadRequestError(
                "Model provider rejected the request",
                details={"status_code": exc.code},
            )
        return LLMError("Model call failed", details=details)


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, LLMInvalidResponseError):
        return True
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)):
        return True
    if isinstance(exc, errors.APIError):
        return exc.code in _TRANSIENT_STATUS_CODES
    return False


def _schema_json(schema: type[SchemaT]) -> str:
    return json.dumps(schema.model_json_schema())


def _finish_reason(response: types.GenerateContentResponse) -> types.FinishReason | None:
    if not response.candidates:
        return None
    return response.candidates[0].finish_reason


def _content(response: types.GenerateContentResponse) -> str | None:
    if not response.candidates:
        return None
    content = response.candidates[0].content
    if not content or not content.parts:
        return None
    # A response can split its answer across several parts, and a thinking
    # model can put a thought part before the real one - reading only the
    # first part risks reading an empty or irrelevant one and reporting no
    # answer when a real one exists further down the list.
    texts = [part.text for part in content.parts if not part.thought and part.text]
    joined = "".join(texts).strip()
    return joined or None


def _usage_fields(response: types.GenerateContentResponse) -> dict[str, Any]:
    usage = response.usage_metadata
    if usage is None:
        return {}
    fields: dict[str, Any] = {
        "input_tokens": usage.prompt_token_count,
        "output_tokens": usage.candidates_token_count,
        "total_tokens": usage.total_token_count,
    }
    if usage.thoughts_token_count is not None:
        fields["reasoning_tokens"] = usage.thoughts_token_count
    return fields


def _retry_after_seconds(exception: BaseException | None) -> float | None:
    if not isinstance(exception, errors.APIError) or exception.code != 429:
        return None
    response = getattr(exception, "response", None)
    header = getattr(response, "headers", None)
    retry_after = header.get("retry-after") if header is not None else None
    if retry_after is None:
        return None
    try:
        return float(retry_after)
    except ValueError:
        return None
