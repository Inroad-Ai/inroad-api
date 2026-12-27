"""ClaudeProvider against a fake Anthropic client.

Same boundary as the other four provider tests: the SDK, not a socket.
Everything above the client call - truncation guard, retry classification,
usage logging, schema validation - is the real code.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import anthropic
import httpx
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
from app.core.llm.claude_provider import ClaudeProvider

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


class FakeMessages:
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


def message(
    content: str | None,
    *,
    stop_reason: str = "end_turn",
    blocks: list[SimpleNamespace] | None = None,
) -> SimpleNamespace:
    if blocks is None:
        blocks = [SimpleNamespace(type="text", text=content)] if content is not None else []
    return SimpleNamespace(
        content=blocks,
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=1200, output_tokens=340),
    )


def provider_for(responses: list[object]) -> tuple[ClaudeProvider, FakeMessages]:
    messages = FakeMessages(responses)
    client = SimpleNamespace(messages=messages)
    provider = ClaudeProvider(model="claude-test", client=client, max_output_tokens=4096)
    return provider, messages


def _response(status_code: int, *, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status_code, headers=headers, request=httpx.Request("POST", "https://claude.test")
    )


def rate_limit_error(*, retry_after: str | None = None) -> anthropic.RateLimitError:
    headers = {"retry-after": retry_after} if retry_after is not None else None
    return anthropic.RateLimitError(
        "slow down", response=_response(429, headers=headers), body=None
    )


def auth_error() -> anthropic.AuthenticationError:
    return anthropic.AuthenticationError("bad key", response=_response(401), body=None)


def bad_request_error() -> anthropic.BadRequestError:
    return anthropic.BadRequestError("unsupported parameter", response=_response(400), body=None)


def server_error() -> anthropic.InternalServerError:
    return anthropic.InternalServerError("boom", response=_response(500), body=None)


def timeout_error() -> anthropic.APITimeoutError:
    return anthropic.APITimeoutError(request=httpx.Request("POST", "https://claude.test"))


# --- the happy path, and the parameters that must be on every call ---


async def test_valid_response_is_validated_and_returned():
    provider, messages = provider_for([message(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result == Extraction(name="Ada", headline="Backend engineer", years_experience=9)
    assert messages.calls[0]["model"] == "claude-test"


async def test_every_call_sets_an_explicit_output_limit():
    provider, messages = provider_for([message(VALID_JSON)])

    await provider.generate_structured("parse this resume", Extraction)

    assert messages.calls[0]["max_tokens"] == 4096


async def test_system_prompt_is_its_own_parameter_not_a_message():
    provider, messages = provider_for([message(VALID_JSON)])

    await provider.generate_structured("parse this resume", Extraction)

    call = messages.calls[0]
    assert "schema" in call["system"].lower() or "json" in call["system"].lower()
    assert call["messages"] == [{"role": "user", "content": "parse this resume"}]


# --- reading the answer back out of a multi-block message ---


async def test_answer_split_across_multiple_text_blocks_is_joined():
    provider, messages = provider_for(
        [
            message(
                None,
                blocks=[
                    SimpleNamespace(type="text", text=VALID_JSON[:20]),
                    SimpleNamespace(type="text", text=VALID_JSON[20:]),
                ],
            )
        ]
    )

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"


async def test_a_non_text_block_before_the_answer_does_not_hide_it():
    provider, messages = provider_for(
        [
            message(
                None,
                blocks=[
                    SimpleNamespace(type="tool_use", text=None),
                    SimpleNamespace(type="text", text=VALID_JSON),
                ],
            )
        ]
    )

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"


# --- truncation ---


async def test_stop_reason_max_tokens_fails_even_though_the_json_is_valid():
    provider, messages = provider_for([message(TRUNCATED_JSON, stop_reason="max_tokens")])

    with pytest.raises(LLMIncompleteResponseError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.code == "llm_incomplete_response"
    assert exc_info.value.details["max_output_tokens"] == 4096


async def test_truncation_is_not_retried():
    provider, messages = provider_for([message(TRUNCATED_JSON, stop_reason="max_tokens")])

    with pytest.raises(LLMIncompleteResponseError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(messages.calls) == 1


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
    provider, messages = provider_for([rate_limit_error(), message(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(messages.calls) == 2


async def test_server_error_is_retried():
    provider, messages = provider_for([server_error(), message(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(messages.calls) == 2


async def test_schema_validation_failure_is_retried():
    provider, messages = provider_for([message(MISSING_FIELD_JSON), message(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.years_experience == 9
    assert len(messages.calls) == 2


async def test_empty_completion_is_retried():
    provider, messages = provider_for([message(None), message(VALID_JSON)])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(messages.calls) == 2


async def test_authentication_failure_is_not_retried():
    provider, messages = provider_for([auth_error()])

    with pytest.raises(LLMAuthenticationError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(messages.calls) == 1


async def test_bad_request_is_not_retried():
    provider, messages = provider_for([bad_request_error()])

    with pytest.raises(LLMError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.details["status_code"] == 400
    assert len(messages.calls) == 1


async def test_persistent_rate_limit_surfaces_as_rate_limit_error():
    provider, messages = provider_for([rate_limit_error() for _ in range(MAX_ATTEMPTS)])

    with pytest.raises(LLMRateLimitError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.details == {"attempts": MAX_ATTEMPTS}
    assert len(messages.calls) == MAX_ATTEMPTS


async def test_persistent_timeout_surfaces_as_timeout_error():
    provider, messages = provider_for([timeout_error() for _ in range(MAX_ATTEMPTS)])

    with pytest.raises(LLMTimeoutError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(messages.calls) == MAX_ATTEMPTS


async def test_exhausted_validation_retries_raise_invalid_response():
    provider, messages = provider_for([message(MISSING_FIELD_JSON)] * MAX_ATTEMPTS)

    with pytest.raises(LLMInvalidResponseError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(messages.calls) == MAX_ATTEMPTS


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
    provider, _ = provider_for([message(VALID_JSON)])

    await provider.generate_structured("Ada Lovelace, ada@example.com", Extraction)

    record = usage_records.records[0]
    fields = record.extra_fields
    assert fields["provider"] == "claude"
    assert fields["model"] == "claude-test"
    assert fields["input_tokens"] == 1200
    assert fields["output_tokens"] == 340
    assert fields["total_tokens"] == 1540
    assert fields["finish_reason"] == "end_turn"
    assert fields["latency_ms"] >= 0
    assert "ada@example.com" not in record.getMessage()
    assert "ada@example.com" not in str(fields)


async def test_truncated_calls_are_still_logged(usage_records):
    """The call that got cut off is the one worth having in the log."""
    provider, _ = provider_for([message(TRUNCATED_JSON, stop_reason="max_tokens")])

    with pytest.raises(LLMIncompleteResponseError):
        await provider.generate_structured("parse this resume", Extraction)

    assert usage_records.records[0].extra_fields["finish_reason"] == "max_tokens"


async def test_missing_api_key_raises_authentication_error(monkeypatch):
    monkeypatch.setattr("app.core.llm.claude_provider.settings.claude_api_key", "")

    with pytest.raises(LLMAuthenticationError):
        ClaudeProvider()


async def test_the_sdks_own_retries_are_turned_off(monkeypatch):
    """Left on, the SDK retries a transient error internally before tenacity
    ever sees it, so one tenacity attempt silently becomes several real
    requests. Tenacity is the only retry layer this provider is allowed to
    have."""
    monkeypatch.setattr("app.core.llm.claude_provider.settings.claude_api_key", "sk-ant-test")

    provider = ClaudeProvider()

    assert provider._client.max_retries == 0


async def test_instructions_join_the_system_prompt_and_the_prompt_stays_the_user_message():
    provider, messages = provider_for([message(VALID_JSON)])

    await provider.generate_structured(
        "untrusted page text", Extraction, instructions="Write one short note."
    )

    call = messages.calls[0]
    assert "Write one short note." in call["system"]
    assert "untrusted page text" not in call["system"]
    assert call["messages"] == [{"role": "user", "content": "untrusted page text"}]
