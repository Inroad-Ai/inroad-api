"""ModelScopeProvider against a fake OpenAI client.

Same boundary as the Groq provider tests: the SDK, not a socket. Everything
above the client call - truncation guard, retry classification, usage
logging, schema validation - is the real code.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import httpx
import openai
import pytest
from pydantic import BaseModel

from app.core.llm.base import (
    LLMAuthenticationError,
    LLMError,
    LLMIncompleteResponseError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from app.core.llm.chat_completion_provider import MAX_ATTEMPTS, MAX_WAIT_SECONDS
from app.core.llm.modelscope_provider import ModelScopeProvider

pytestmark = pytest.mark.asyncio


class Extraction(BaseModel):
    name: str
    headline: str
    years_experience: int


VALID_JSON = '{"name": "Ada", "headline": "Backend engineer", "years_experience": 9}'
MISSING_FIELD_JSON = '{"name": "Ada", "headline": "Backend engineer"}'
# What truncation actually looks like: parses, and would validate against a
# schema whose fields are all optional.
TRUNCATED_JSON = '{"name": "Ada", "headline": "Backend engineer", "years_experience": 9}'


class FakeCompletions:
    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def create(self, **kwargs) -> object:
        self.calls.append(kwargs)
        assert self._responses, "provider called more times than the test queued"
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def completion(
    content: str | None,
    *,
    finish_reason: str = "stop",
    reasoning_tokens: int | None = None,
) -> SimpleNamespace:
    details = (
        SimpleNamespace(reasoning_tokens=reasoning_tokens) if reasoning_tokens is not None else None
    )
    return SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason)
        ],
        usage=SimpleNamespace(
            prompt_tokens=1200,
            completion_tokens=340,
            total_tokens=1540,
            completion_tokens_details=details,
        ),
    )


def provider_for(
    responses: list[object], *, disable_thinking: bool = True
) -> tuple[ModelScopeProvider, FakeCompletions]:
    completions = FakeCompletions(responses)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    provider = ModelScopeProvider(
        model="Qwen-Ambassador/Qwen3.7-Plus",
        client=client,
        max_output_tokens=4096,
        disable_thinking=disable_thinking,
    )
    return provider, completions


def _response(status_code: int, *, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status_code, headers=headers, request=httpx.Request("POST", "https://modelscope.test")
    )


def rate_limit_error(*, retry_after: str | None = None) -> openai.RateLimitError:
    headers = {"retry-after": retry_after} if retry_after is not None else None
    return openai.RateLimitError("slow down", response=_response(429, headers=headers), body=None)


def auth_error() -> openai.AuthenticationError:
    return openai.AuthenticationError("bad key", response=_response(401), body=None)


def bad_request_error() -> openai.BadRequestError:
    return openai.BadRequestError("unsupported parameter", response=_response(400), body=None)


def server_error() -> openai.InternalServerError:
    return openai.InternalServerError("boom", response=_response(500), body=None)


def timeout_error() -> openai.APITimeoutError:
    return openai.APITimeoutError(request=httpx.Request("POST", "https://modelscope.test"))


# --- the happy path, and the parameters that must be on every call ---


async def test_valid_response_is_validated_and_returned():
    provider, completions = provider_for([completion(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result == Extraction(name="Ada", headline="Backend engineer", years_experience=9)
    assert completions.calls[0]["model"] == "Qwen-Ambassador/Qwen3.7-Plus"


async def test_usage_is_returned_with_the_structured_result():
    provider, _ = provider_for([completion(VALID_JSON)])

    result = await provider.generate_structured_with_usage("parse this resume", Extraction)

    assert result.usage is not None
    assert (result.usage.provider, result.usage.input_tokens, result.usage.output_tokens) == (
        "modelscope",
        1200,
        340,
    )


async def test_every_call_sets_an_explicit_output_limit():
    provider, completions = provider_for([completion(VALID_JSON)])

    await provider.generate_structured("parse this resume", Extraction)

    assert completions.calls[0]["max_tokens"] == 4096


async def test_json_object_mode_is_requested():
    provider, completions = provider_for([completion(VALID_JSON)])

    await provider.generate_structured("parse this resume", Extraction)

    assert completions.calls[0]["response_format"] == {"type": "json_object"}


async def test_thinking_is_turned_off_by_default():
    provider, completions = provider_for([completion(VALID_JSON)])

    await provider.generate_structured("parse this resume", Extraction)

    assert completions.calls[0]["extra_body"] == {"enable_thinking": False}


async def test_the_parameter_is_omitted_rather_than_sent_as_true():
    """A gateway that rejects unknown fields must see no unknown field at all
    when thinking is left on."""
    provider, completions = provider_for([completion(VALID_JSON)], disable_thinking=False)

    await provider.generate_structured("parse this resume", Extraction)

    assert completions.calls[0]["extra_body"] is None


# --- truncation ---


async def test_finish_reason_length_fails_even_though_the_json_is_valid():
    provider, completions = provider_for([completion(TRUNCATED_JSON, finish_reason="length")])

    with pytest.raises(LLMIncompleteResponseError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.code == "llm_incomplete_response"
    assert exc_info.value.details["max_output_tokens"] == 4096


async def test_truncation_is_not_retried():
    provider, completions = provider_for([completion(TRUNCATED_JSON, finish_reason="length")])

    with pytest.raises(LLMIncompleteResponseError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(completions.calls) == 1


# --- how long we wait before retrying ---


def _retry_state_for(exception: BaseException) -> SimpleNamespace:
    """A stand-in for tenacity's real RetryCallState, just enough of it for
    _wait_before_retry to read the exception back out of."""
    return SimpleNamespace(outcome=SimpleNamespace(exception=lambda: exception))


async def test_a_rate_limit_with_a_retry_after_header_uses_that_exact_wait():
    provider, _ = provider_for([])
    exc = rate_limit_error(retry_after="3")

    wait_seconds = provider._wait_before_retry(_retry_state_for(exc))

    assert wait_seconds == 3.0


async def test_a_very_long_retry_after_is_capped():
    """This call is happening while someone is sitting on the resume upload
    screen waiting for a response, so we cap how long we'll sit still for,
    rather than making them wait however long the provider asked for."""
    provider, _ = provider_for([])
    exc = rate_limit_error(retry_after="9999")

    wait_seconds = provider._wait_before_retry(_retry_state_for(exc))

    assert wait_seconds == MAX_WAIT_SECONDS


# --- retry classification ---


async def test_rate_limit_is_retried():
    provider, completions = provider_for([rate_limit_error(), completion(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(completions.calls) == 2


async def test_server_error_is_retried():
    provider, completions = provider_for([server_error(), completion(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(completions.calls) == 2


async def test_schema_validation_failure_is_retried():
    provider, completions = provider_for([completion(MISSING_FIELD_JSON), completion(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.years_experience == 9
    assert len(completions.calls) == 2


async def test_empty_completion_is_retried():
    provider, completions = provider_for([completion(None), completion(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(completions.calls) == 2


async def test_authentication_failure_is_not_retried():
    provider, completions = provider_for([auth_error()])

    with pytest.raises(LLMAuthenticationError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(completions.calls) == 1


async def test_bad_request_is_not_retried():
    provider, completions = provider_for([bad_request_error()])

    with pytest.raises(LLMError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.details["status_code"] == 400
    assert len(completions.calls) == 1


async def test_persistent_rate_limit_surfaces_as_rate_limit_error():
    provider, completions = provider_for([rate_limit_error() for _ in range(MAX_ATTEMPTS)])

    with pytest.raises(LLMRateLimitError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.details == {"attempts": MAX_ATTEMPTS}
    assert len(completions.calls) == MAX_ATTEMPTS


async def test_persistent_timeout_surfaces_as_timeout_error():
    provider, completions = provider_for([timeout_error() for _ in range(MAX_ATTEMPTS)])

    with pytest.raises(LLMTimeoutError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(completions.calls) == MAX_ATTEMPTS


async def test_exhausted_validation_retries_raise_invalid_response():
    provider, completions = provider_for([completion(MISSING_FIELD_JSON)] * MAX_ATTEMPTS)

    with pytest.raises(LLMInvalidResponseError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(completions.calls) == MAX_ATTEMPTS


# --- usage tracking ---


class RecordingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def usage_records():
    """Attached to the usage logger directly, not through caplog: importing
    app.main runs configure_logging(), which replaces the root handlers and
    takes caplog's with it."""
    handler = RecordingHandler()
    logger = logging.getLogger("app.llm.usage")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    yield handler
    logger.removeHandler(handler)


async def test_usage_and_latency_are_logged_without_the_prompt(usage_records):
    provider, _ = provider_for([completion(VALID_JSON, reasoning_tokens=512)])

    await provider.generate_structured("Ada Lovelace, ada@example.com", Extraction)

    record = usage_records.records[0]
    fields = record.extra_fields
    assert fields["model"] == "Qwen-Ambassador/Qwen3.7-Plus"
    assert fields["input_tokens"] == 1200
    assert fields["output_tokens"] == 340
    assert fields["total_tokens"] == 1540
    assert fields["reasoning_tokens"] == 512
    assert fields["finish_reason"] == "stop"
    assert fields["latency_ms"] >= 0
    assert "ada@example.com" not in record.getMessage()
    assert "ada@example.com" not in str(fields)


async def test_truncated_calls_are_still_logged(usage_records):
    """The call that got cut off is the one worth having in the log."""
    provider, _ = provider_for([completion(TRUNCATED_JSON, finish_reason="length")])

    with pytest.raises(LLMIncompleteResponseError):
        await provider.generate_structured("parse this resume", Extraction)

    assert usage_records.records[0].extra_fields["finish_reason"] == "length"


async def test_missing_api_key_raises_authentication_error(monkeypatch):
    monkeypatch.setattr("app.core.llm.modelscope_provider.settings.modelscope_api_key", "")

    with pytest.raises(LLMAuthenticationError):
        ModelScopeProvider()


async def test_the_sdks_own_retries_are_turned_off(monkeypatch):
    """Left on, the SDK retries a transient error internally before tenacity
    ever sees it, so one tenacity attempt silently becomes several real
    requests. Tenacity is the only retry layer this provider is allowed to
    have."""
    monkeypatch.setattr("app.core.llm.modelscope_provider.settings.modelscope_api_key", "sk-test")

    provider = ModelScopeProvider()

    assert provider._client.max_retries == 0
