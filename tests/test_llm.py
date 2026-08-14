"""GroqProvider against a fake Groq client.

The Groq SDK is the boundary here, not a socket, so there's no HTTP layer for
httpx.MockTransport to fake through - the same reasoning the auth tests use
for talking to Postgres directly. Everything above the client call is real.
"""

from __future__ import annotations

from types import SimpleNamespace

import groq
import httpx
import pytest
from pydantic import BaseModel

from app.core.llm.base import LLMError, LLMIncompleteResponseError
from app.core.llm.groq_provider import MAX_ATTEMPTS, GroqProvider
from app.core.settings import settings

pytestmark = pytest.mark.asyncio


class Extraction(BaseModel):
    name: str
    headline: str
    years_experience: int


VALID_JSON = '{"name": "Ada", "headline": "Backend engineer", "years_experience": 9}'
MISSING_FIELD_JSON = '{"name": "Ada", "headline": "Backend engineer"}'


class FakeCompletions:
    """Yields one queued response per call. An Exception in the queue is
    raised instead of returned, which is how an API failure is simulated."""

    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def create(self, **kwargs) -> object:
        self.calls.append(kwargs)
        assert self._responses, "provider called more times than the test queued"
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, SimpleNamespace):
            return response
        return _completion(response)


def _completion(content: str | None, *, finish_reason: str = "stop") -> SimpleNamespace:
    message = SimpleNamespace(content=content)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)]
    )


def provider_for(responses: list[object]) -> tuple[GroqProvider, FakeCompletions]:
    completions = FakeCompletions(responses)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return GroqProvider(model="test-model", client=client), completions


def api_error() -> groq.APIError:
    return groq.APIConnectionError(request=httpx.Request("POST", "https://api.groq.com"))


async def test_valid_response_is_validated_and_returned():
    provider, completions = provider_for([VALID_JSON])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result == Extraction(name="Ada", headline="Backend engineer", years_experience=9)
    assert len(completions.calls) == 1
    assert completions.calls[0]["model"] == "test-model"
    assert completions.calls[0]["response_format"] == {"type": "json_object"}


async def test_schema_validation_failure_is_retried():
    provider, completions = provider_for([MISSING_FIELD_JSON, VALID_JSON])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.years_experience == 9
    assert len(completions.calls) == 2


async def test_api_error_is_retried():
    provider, completions = provider_for([api_error(), VALID_JSON])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(completions.calls) == 2


async def test_empty_completion_is_retried():
    provider, completions = provider_for([None, VALID_JSON])

    result = await provider.generate_structured("parse this resume", Extraction)

    assert result.name == "Ada"
    assert len(completions.calls) == 2


async def test_exhausted_retries_raise_llm_error():
    provider, completions = provider_for([MISSING_FIELD_JSON] * MAX_ATTEMPTS)

    with pytest.raises(LLMError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.code == "llm_failed"
    assert exc_info.value.details == {"attempts": MAX_ATTEMPTS}
    assert len(completions.calls) == MAX_ATTEMPTS


async def test_persistent_api_error_raises_llm_error():
    provider, completions = provider_for([api_error() for _ in range(MAX_ATTEMPTS)])

    with pytest.raises(LLMError):
        await provider.generate_structured("parse this resume", Extraction)

    assert len(completions.calls) == MAX_ATTEMPTS


async def test_truncated_response_fails_and_is_not_retried():
    """Valid JSON that validates cleanly, cut short by the output limit. The
    only signal that it is incomplete is finish_reason."""
    provider, completions = provider_for([_completion(VALID_JSON, finish_reason="length")])

    with pytest.raises(LLMIncompleteResponseError) as exc_info:
        await provider.generate_structured("parse this resume", Extraction)

    assert exc_info.value.code == "llm_incomplete_response"
    assert len(completions.calls) == 1


async def test_every_call_sets_an_explicit_output_limit():
    provider, completions = provider_for([VALID_JSON])

    await provider.generate_structured("parse this resume", Extraction)

    assert completions.calls[0]["max_tokens"] == settings.llm_max_output_tokens


async def test_missing_api_key_raises_llm_error(monkeypatch):
    monkeypatch.setattr("app.core.llm.groq_provider.settings.groq_api_key", "")

    with pytest.raises(LLMError):
        GroqProvider()
