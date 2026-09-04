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
