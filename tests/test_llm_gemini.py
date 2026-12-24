"""GeminiProvider against a fake google-genai client.

Same boundary as the other three provider tests: the SDK, not a socket.
Everything above the client call - truncation guard, retry classification,
usage logging, schema validation - is the real code.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors, types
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
from app.core.llm.gemini_provider import GeminiProvider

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


class FakeModels:
    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def generate_content(self, **kwargs) -> object:
        self.calls.append(kwargs)
        assert self._responses, "provider called more times than the test queued"
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def response(
    content: str | None,
    *,
    finish_reason: types.FinishReason = types.FinishReason.STOP,
    parts: list[SimpleNamespace] | None = None,
) -> SimpleNamespace:
    if parts is None:
        parts = [SimpleNamespace(text=content, thought=None)]
    return SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(parts=parts),
                finish_reason=finish_reason,
            )
        ],
        usage_metadata=SimpleNamespace(
            prompt_token_count=1200,
            candidates_token_count=340,
            total_token_count=1540,
            thoughts_token_count=None,
        ),
    )


def provider_for(responses: list[object]) -> tuple[GeminiProvider, FakeModels]:
    models = FakeModels(responses)
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    provider = GeminiProvider(model="gemini-test", client=client, max_output_tokens=4096)
    return provider, models


def _response(status_code: int, *, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status_code, headers=headers, request=httpx.Request("POST", "https://gemini.test")
    )


def api_error(code: int, *, retry_after: str | None = None) -> errors.APIError:
    headers = {"retry-after": retry_after} if retry_after is not None else None
    return errors.APIError(
        code, {"error": {"message": "boom", "status": "ERROR"}}, _response(code, headers=headers)
    )


def rate_limit_error(*, retry_after: str | None = None) -> errors.APIError:
    return api_error(429, retry_after=retry_after)


def auth_error() -> errors.APIError:
    return api_error(403)


def bad_request_error() -> errors.APIError:
    return api_error(400)


def server_error() -> errors.APIError:
    return api_error(500)


def timeout_error() -> httpx.TimeoutException:
    return httpx.TimeoutException("timed out")


# --- the happy path, and the parameters that must be on every call ---


async def test_valid_response_is_validated_and_returned():
    provider, models = provider_for([response(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result == Extraction(name="Ada", headline="Backend engineer", years_experience=9)
    assert models.calls[0]["model"] == "gemini-test"


async def test_every_call_sets_an_explicit_output_limit():
    provider, models = provider_for([response(VALID_JSON)])

    await provider.generate_structured("parse this resume", Extraction)

    assert models.calls[0]["config"].max_output_tokens == 4096


async def test_json_mime_type_is_requested():
    provider, models = provider_for([response(VALID_JSON)])

    await provider.generate_structured("parse this resume", Extraction)

    assert models.calls[0]["config"].response_mime_type == "application/json"


async def test_automatic_function_calling_is_disabled():
    """No tools are ever passed, so there's nothing to auto-call, but the
    SDK turns this on by default regardless and logs about it every call."""
    provider, models = provider_for([response(VALID_JSON)])

    await provider.generate_structured("parse this resume", Extraction)

    assert models.calls[0]["config"].automatic_function_calling.disable is True


# --- reading the answer back out of a multi-part response ---


async def test_a_thought_part_before_the_answer_does_not_hide_it():
    """A thinking model can put a thought part ahead of the real answer.
    Reading only the first part would report no answer even though one is
    right there in the second part."""
    provider, models = provider_for(
        [
            response(
                None,
                parts=[
                    SimpleNamespace(text="pondering the resume...", thought=True),
                    SimpleNamespace(text=VALID_JSON, thought=None),
                ],
            )
        ]
    )

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"


async def test_answer_split_across_multiple_text_parts_is_joined():
    provider, models = provider_for(
        [
            response(
                None,
                parts=[
                    SimpleNamespace(text=VALID_JSON[:20], thought=None),
                    SimpleNamespace(text=VALID_JSON[20:], thought=None),
                ],
            )
        ]
    )

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"


# --- truncation ---


async def test_finish_reason_max_tokens_fails_even_though_the_json_is_valid():
    provider, models = provider_for(
        [response(TRUNCATED_JSON, finish_reason=types.FinishReason.MAX_TOKENS)]
    )

    with pytest.raises(LLMIncompleteResponseError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.code == "llm_incomplete_response"
    assert exc_info.value.details["max_output_tokens"] == 4096


async def test_truncation_is_not_retried():
    provider, models = provider_for(
        [response(TRUNCATED_JSON, finish_reason=types.FinishReason.MAX_TOKENS)]
    )

    with pytest.raises(LLMIncompleteResponseError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(models.calls) == 1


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
    provider, _ = provider_for([])
    exc = rate_limit_error(retry_after="9999")

    wait_seconds = provider._wait_before_retry(_retry_state_for(exc))

    assert wait_seconds == MAX_WAIT_SECONDS


# --- retry classification ---


async def test_rate_limit_is_retried():
    provider, models = provider_for([rate_limit_error(), response(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(models.calls) == 2


async def test_server_error_is_retried():
    provider, models = provider_for([server_error(), response(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(models.calls) == 2


async def test_connection_timeout_is_retried():
    provider, models = provider_for([timeout_error(), response(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(models.calls) == 2


async def test_schema_validation_failure_is_retried():
    provider, models = provider_for([response(MISSING_FIELD_JSON), response(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.years_experience == 9
    assert len(models.calls) == 2


async def test_empty_completion_is_retried():
    provider, models = provider_for([response(None), response(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(models.calls) == 2


async def test_authentication_failure_is_not_retried():
    provider, models = provider_for([auth_error()])

    with pytest.raises(LLMAuthenticationError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(models.calls) == 1


async def test_bad_request_is_not_retried():
    provider, models = provider_for([bad_request_error()])

    with pytest.raises(LLMError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.details["status_code"] == 400
    assert len(models.calls) == 1


async def test_persistent_rate_limit_surfaces_as_rate_limit_error():
    provider, models = provider_for([rate_limit_error() for _ in range(MAX_ATTEMPTS)])

    with pytest.raises(LLMRateLimitError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.details == {"attempts": MAX_ATTEMPTS}
    assert len(models.calls) == MAX_ATTEMPTS


async def test_persistent_timeout_surfaces_as_timeout_error():
    provider, models = provider_for([timeout_error() for _ in range(MAX_ATTEMPTS)])

    with pytest.raises(LLMTimeoutError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(models.calls) == MAX_ATTEMPTS


async def test_exhausted_validation_retries_raise_invalid_response():
    provider, models = provider_for([response(MISSING_FIELD_JSON)] * MAX_ATTEMPTS)

    with pytest.raises(LLMInvalidResponseError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(models.calls) == MAX_ATTEMPTS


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
    provider, _ = provider_for([response(VALID_JSON)])

    await provider.generate_structured("Ada Lovelace, ada@example.com", Extraction)

    record = usage_records.records[0]
    fields = record.extra_fields
    assert fields["provider"] == "gemini"
    assert fields["model"] == "gemini-test"
    assert fields["input_tokens"] == 1200
    assert fields["output_tokens"] == 340
    assert fields["total_tokens"] == 1540
    assert fields["finish_reason"] == "STOP"
    assert fields["latency_ms"] >= 0
    assert "ada@example.com" not in record.getMessage()
    assert "ada@example.com" not in str(fields)


async def test_truncated_calls_are_still_logged(usage_records):
    """The call that got cut off is the one worth having in the log."""
    provider, _ = provider_for(
        [response(TRUNCATED_JSON, finish_reason=types.FinishReason.MAX_TOKENS)]
    )

    with pytest.raises(LLMIncompleteResponseError):
        await provider.generate_structured("parse this resume", Extraction)

    assert usage_records.records[0].extra_fields["finish_reason"] == "MAX_TOKENS"


async def test_missing_api_key_raises_authentication_error(monkeypatch):
    monkeypatch.setattr("app.core.llm.gemini_provider.settings.gemini_api_key", "")

    with pytest.raises(LLMAuthenticationError):
        GeminiProvider()


async def test_instructions_join_the_system_prompt_and_the_prompt_stays_the_user_message():
    provider, models = provider_for([response(VALID_JSON)])

    await provider.generate_structured(
        "untrusted page text", Extraction, instructions="Write one short note."
    )

    call = models.calls[0]
    assert "Write one short note." in call["config"].system_instruction
    assert "untrusted page text" not in call["config"].system_instruction
    assert call["contents"] == "untrusted page text"
