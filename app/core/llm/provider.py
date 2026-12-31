from __future__ import annotations

from functools import cache

from app.core.llm.base import BaseLLMProvider, LLMError
from app.core.llm.claude_provider import ClaudeProvider
from app.core.llm.gemini_provider import GeminiProvider
from app.core.llm.groq_provider import GroqProvider
from app.core.llm.modelscope_provider import ModelScopeProvider
from app.core.llm.openai_provider import OpenAIProvider
from app.core.llm.xai_provider import XaiProvider
from app.core.settings import OPENAI_MODELS, settings

_PROVIDERS = {
    "modelscope": ModelScopeProvider,
    "groq": GroqProvider,
    "openai": OpenAIProvider,
    "gemini": GeminiProvider,
    "claude": ClaudeProvider,
    "xai": XaiProvider,
}


@cache
def _platform_provider(name: str, setting: str) -> BaseLLMProvider:
    try:
        provider = _PROVIDERS[name]
    except KeyError as exc:
        raise LLMError(f"Unknown {setting} {name!r}") from exc
    return provider()


def get_llm_provider() -> BaseLLMProvider:
    """Built on first use, not at import: a missing API key should fail the
    call that needed a model, not stop the app from starting."""
    return _platform_provider(settings.llm_provider, "LLM_PROVIDER")


def get_resume_parse_llm_provider() -> BaseLLMProvider:
    return _platform_provider(settings.resume_parse_llm_provider, "RESUME_PARSE_LLM_PROVIDER")


# Providers a user may bring their own key for, in the order they are listed.
_USER_KEY_PROVIDERS = {
    "openai": OpenAIProvider,
    "groq": GroqProvider,
    "modelscope": ModelScopeProvider,
    "gemini": GeminiProvider,
    "xai": XaiProvider,
    "claude": ClaudeProvider,
}


def default_model_for(provider: str) -> str:
    """The model a user-key assignment gets when the user doesn't name one:
    the same model the platform runs on that provider."""
    return {
        "openai": settings.openai_model,
        "groq": settings.groq_model,
        "modelscope": settings.modelscope_model,
        "gemini": settings.gemini_model,
        "xai": settings.xai_model,
        "claude": settings.claude_model,
    }[provider]


def models_for(provider: str) -> list[str]:
    """The models a user may pick for their own key: only ones we run and
    know still work, so no one can choose a model that is being retired."""
    if provider == "openai":
        return sorted(OPENAI_MODELS)
    return [default_model_for(provider)]


def user_key_providers() -> list[str]:
    return list(_USER_KEY_PROVIDERS)


def build_llm_provider(*, provider: str, api_key: str, model: str) -> BaseLLMProvider:
    """A provider bound to one user's key and model. Never cached, unlike the
    platform singleton above: a user secret must not outlive the request it
    came in on. The caller closes it (aclose) when the request ends."""
    try:
        provider_cls = _USER_KEY_PROVIDERS[provider]
    except KeyError as exc:
        raise LLMError(f"Unknown LLM provider {provider!r}") from exc
    return provider_cls(api_key=api_key, model=model)
