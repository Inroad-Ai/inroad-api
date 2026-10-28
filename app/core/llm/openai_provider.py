"""BaseLLMProvider backed by OpenAI's own chat completions API, as opposed to
ModelScopeProvider, which points the same SDK at ModelScope's endpoint."""

from __future__ import annotations

import openai
from openai import AsyncOpenAI

from app.core.llm.base import LLMAuthenticationError
from app.core.llm.chat_completion_provider import ChatCompletionProvider, SdkErrorTypes
from app.core.settings import settings

_SDK_ERRORS = SdkErrorTypes(
    base=openai.OpenAIError,
    transient=(
        openai.APIConnectionError,
        openai.APITimeoutError,
        openai.RateLimitError,
        openai.InternalServerError,
    ),
    rate_limit=openai.RateLimitError,
    timeout=openai.APITimeoutError,
    authentication=(openai.AuthenticationError, openai.PermissionDeniedError),
    bad_request=(openai.BadRequestError, openai.NotFoundError),
)


class OpenAIProvider(ChatCompletionProvider):
    def __init__(
        self,
        *,
        model: str | None = None,
        client: AsyncOpenAI | None = None,
        max_output_tokens: int | None = None,
        api_key: str | None = None,
    ) -> None:
        super().__init__(
            provider_name="openai",
            model=model or settings.openai_model,
            client=client or self._build_client(api_key),
            max_output_tokens=max_output_tokens or settings.llm_max_output_tokens,
            sdk_errors=_SDK_ERRORS,
        )

    @staticmethod
    def _build_client(api_key: str | None = None) -> AsyncOpenAI:
        key = api_key or settings.openai_api_key
        if not key:
            raise LLMAuthenticationError("OPENAI_API_KEY is not set")
        return AsyncOpenAI(
            api_key=key,
            timeout=settings.llm_timeout_seconds,
            # See ChatCompletionProvider._build_client's docstring: tenacity
            # is the one retry layer this project uses.
            max_retries=0,
        )
