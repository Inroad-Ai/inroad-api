"""Validates a user-supplied LLM provider key before it's stored, the same
way hunter.validate_key does for enrichment: a free, read-only call that
costs nothing and tells us the key works. Each base URL is a constant here,
never user input - the user pastes a key, not an endpoint (SSRF)."""

from __future__ import annotations

import httpx

from app.core.errors import AppError
from app.core.llm.xai_provider import XAI_BASE_URL
from app.core.settings import settings

# List-models endpoints, free on every provider. A 200 means the key is accepted;
# anything else but a rate limit means it isn't (xAI answers a wrong key with 400).
_OPENAI_MODELS_URL = "https://api.openai.com/v1/models"
_GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
# Gemini lists models under its own versioned path and takes the key in its
# own header. Never the ?key= query param: URLs end up in proxy and access logs.
_GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
_CLAUDE_MODELS_URL = "https://api.anthropic.com/v1/models"


def _accepted(response: httpx.Response, provider: str) -> bool:
    # A rate-limited key may be perfectly good, so don't report it as rejected.
    if response.status_code == 429:
        raise AppError(
            "connection_rate_limited",
            f"{provider} is rate limiting this key right now. Try again in a minute.",
            status_code=429,
        )
    return response.status_code == 200


async def _bearer_ok(url: str, api_key: str, client: httpx.AsyncClient, provider: str) -> bool:
    response = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})
    return _accepted(response, provider)


async def validate_openai(api_key: str, client: httpx.AsyncClient) -> bool:
    return await _bearer_ok(_OPENAI_MODELS_URL, api_key, client, "openai")


async def validate_groq(api_key: str, client: httpx.AsyncClient) -> bool:
    return await _bearer_ok(_GROQ_MODELS_URL, api_key, client, "groq")


async def validate_modelscope(api_key: str, client: httpx.AsyncClient) -> bool:
    # modelscope_base_url is operator config, not user input: still a fixed
    # URL from this process's settings, never a value the request carried.
    url = f"{settings.modelscope_base_url.rstrip('/')}/models"
    return await _bearer_ok(url, api_key, client, "modelscope")


async def validate_gemini(api_key: str, client: httpx.AsyncClient) -> bool:
    response = await client.get(_GEMINI_MODELS_URL, headers={"x-goog-api-key": api_key})
    return _accepted(response, "gemini")


async def validate_xai(api_key: str, client: httpx.AsyncClient) -> bool:
    return await _bearer_ok(f"{XAI_BASE_URL}/models", api_key, client, "xai")


async def validate_claude(api_key: str, client: httpx.AsyncClient) -> bool:
    response = await client.get(
        _CLAUDE_MODELS_URL, headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    )
    return _accepted(response, "claude")
