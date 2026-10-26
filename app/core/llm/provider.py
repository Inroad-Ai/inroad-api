from __future__ import annotations

from functools import lru_cache

from app.core.llm.base import BaseLLMProvider, LLMError
from app.core.llm.claude_provider import ClaudeProvider
from app.core.llm.gemini_provider import GeminiProvider
from app.core.llm.groq_provider import GroqProvider
from app.core.llm.modelscope_provider import ModelScopeProvider
from app.core.llm.openai_provider import OpenAIProvider
from app.core.settings import settings

_PROVIDERS = {
    "modelscope": ModelScopeProvider,
    "groq": GroqProvider,
    "openai": OpenAIProvider,
    "gemini": GeminiProvider,
    "claude": ClaudeProvider,
}


@lru_cache(maxsize=1)
def get_llm_provider() -> BaseLLMProvider:
    """Built on first use, not at import: a missing API key should fail the
    call that needed a model, not stop the app from starting."""
    try:
        provider = _PROVIDERS[settings.llm_provider]
    except KeyError as exc:
        raise LLMError(f"Unknown LLM_PROVIDER {settings.llm_provider!r}") from exc
    return provider()


# Providers a user may bring their own key for. A subset of _PROVIDERS:
# claude has no per-user path yet, so it isn't offered for assignment.
_USER_KEY_PROVIDERS = {
    "openai": OpenAIProvider,
    "groq": GroqProvider,
    "modelscope": ModelScopeProvider,
    "gemini": GeminiProvider,
}


def build_llm_provider(*, provider: str, api_key: str, model: str) -> BaseLLMProvider:
    """A provider bound to one user's key and model. Never cached, unlike the
    platform singleton above: a user secret must not outlive the request it
    came in on. The caller closes it (aclose) when the request ends."""
    try:
        provider_cls = _USER_KEY_PROVIDERS[provider]
    except KeyError as exc:
        raise LLMError(f"Unknown LLM provider {provider!r}") from exc
    return provider_cls(api_key=api_key, model=model)
