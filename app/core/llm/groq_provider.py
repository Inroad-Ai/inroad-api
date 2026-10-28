"""BaseLLMProvider backed by Groq's async client."""

from __future__ import annotations

import groq
from groq import AsyncGroq

from app.core.llm.base import LLMAuthenticationError
from app.core.llm.chat_completion_provider import ChatCompletionProvider, SdkErrorTypes
from app.core.settings import settings

# Groq's SDK is built by the same generator OpenAI's is (Stainless), so it
# raises the identically-named, identically-shaped exception classes under
# the groq module instead of the openai one.
_SDK_ERRORS = SdkErrorTypes(
    base=groq.GroqError,
    transient=(
        groq.APIConnectionError,
        groq.APITimeoutError,
        groq.RateLimitError,
        groq.InternalServerError,
    ),
    rate_limit=groq.RateLimitError,
    timeout=groq.APITimeoutError,
    authentication=(groq.AuthenticationError, groq.PermissionDeniedError),
    bad_request=(groq.BadRequestError, groq.NotFoundError),
)


class GroqProvider(ChatCompletionProvider):
    def __init__(
        self,
        *,
        model: str | None = None,
        client: AsyncGroq | None = None,
        max_output_tokens: int | None = None,
        api_key: str | None = None,
    ) -> None:
        super().__init__(
            provider_name="groq",
            model=model or settings.groq_model,
            client=client or self._build_client(api_key),
            max_output_tokens=max_output_tokens or settings.llm_max_output_tokens,
            sdk_errors=_SDK_ERRORS,
        )

    @staticmethod
    def _build_client(api_key: str | None = None) -> AsyncGroq:
        key = api_key or settings.groq_api_key
        if not key:
            raise LLMAuthenticationError("GROQ_API_KEY is not set")
        return AsyncGroq(
            api_key=key,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
        )
