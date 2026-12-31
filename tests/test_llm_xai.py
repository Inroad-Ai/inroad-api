"""XaiProvider (Grok) through the real OpenAI SDK, with only the network replaced:
the endpoint it calls, and the one way xAI's errors differ from OpenAI's."""

from __future__ import annotations

import json

import httpx2
import pytest
from openai import AsyncOpenAI
from pydantic import BaseModel

from app.core.llm.base import LLMAuthenticationError, LLMBadRequestError
from app.core.llm.xai_provider import XAI_BASE_URL, XaiProvider


class Extraction(BaseModel):
    name: str


def _provider(status: int, body: dict) -> tuple[XaiProvider, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(status, json=body)

    client = AsyncOpenAI(
        api_key="k",
        base_url=XAI_BASE_URL,
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(answer)),
    )
    return XaiProvider(client=client), seen


async def test_an_answer_is_validated_and_comes_from_xai():
    message = {"role": "assistant", "content": '{"name": "Ada"}'}
    provider, seen = _provider(
        200,
        {
            "id": "r",
            "object": "chat.completion",
            "created": 1,
            "model": "grok",
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        },
    )
    assert await provider.generate_structured("parse", Extraction) == Extraction(name="Ada")
    assert str(seen[0].url) == "https://api.x.ai/v1/chat/completions"
    assert json.loads(seen[0].content)["model"] == "grok-4.20-non-reasoning"


async def test_a_wrong_key_is_a_rejected_key_although_xai_answers_400():
    provider, _ = _provider(
        400, {"code": "invalid-argument", "error": "Incorrect API key provided. Get one from xAI."}
    )
    with pytest.raises(LLMAuthenticationError):
        await provider.generate_structured("parse", Extraction)


async def test_any_other_400_is_a_bad_request():
    provider, _ = _provider(400, {"code": "invalid-argument", "error": "Unknown field."})
    with pytest.raises(LLMBadRequestError):
        await provider.generate_structured("parse", Extraction)


async def test_a_missing_key_fails_the_call_that_needed_it():
    with pytest.raises(LLMAuthenticationError):
        XaiProvider()
