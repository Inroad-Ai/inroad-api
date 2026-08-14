from __future__ import annotations

from functools import lru_cache

from app.core.llm.base import BaseLLMProvider
from app.core.llm.groq_provider import GroqProvider


@lru_cache(maxsize=1)
def get_llm_provider() -> BaseLLMProvider:
    """Built on first use, not at import: a missing GROQ_API_KEY should fail
    the call that needed a model, not stop the app from starting."""
    return GroqProvider()
