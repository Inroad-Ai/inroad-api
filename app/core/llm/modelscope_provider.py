"""BaseLLMProvider backed by ModelScope's OpenAI-compatible API-Inference
endpoint."""

from __future__ import annotations

from typing import Any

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


class ModelScopeProvider(ChatCompletionProvider):
    def __init__(
        self,
        *,
        model: str | None = None,
        client: AsyncOpenAI | None = None,
        max_output_tokens: int | None = None,
        disable_thinking: bool | None = None,
        api_key: str | None = None,
    ) -> None:
        if disable_thinking is None:
            disable_thinking = settings.modelscope_disable_thinking
        # Omitted entirely rather than sent as true: a gateway that rejects
        # unknown fields would then fail every call, and BadRequestError is
        # deliberately not retryable.
        self._extra_body = {"enable_thinking": False} if disable_thinking else None
        super().__init__(
            provider_name="modelscope",
            model=model or settings.modelscope_model,
            client=client or self._build_client(api_key),
            max_output_tokens=max_output_tokens or settings.llm_max_output_tokens,
            sdk_errors=_SDK_ERRORS,
        )

    @staticmethod
    def _build_client(api_key: str | None = None) -> AsyncOpenAI:
        key = api_key or settings.modelscope_api_key
        if not key:
            raise LLMAuthenticationError("MODELSCOPE_API_KEY is not set")
        return AsyncOpenAI(
            api_key=key,
            # Fixed per-provider base URL from settings, never user input.
            base_url=settings.modelscope_base_url,
            timeout=settings.llm_timeout_seconds,
            # See ChatCompletionProvider._build_client's docstring: tenacity
            # is the one retry layer this project uses.
            max_retries=0,
        )

    def _extra_create_kwargs(self) -> dict[str, Any]:
        return {"extra_body": self._extra_body}

    def _extra_usage_fields(self) -> dict[str, Any]:
        return {"thinking_disabled": self._extra_body is not None}
