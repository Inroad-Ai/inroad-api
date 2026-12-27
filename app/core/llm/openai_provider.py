"""BaseLLMProvider backed by OpenAI's own chat completions API, as opposed to
ModelScopeProvider, which points the same SDK at ModelScope's endpoint."""

from __future__ import annotations

from typing import Any

import openai
from openai import AsyncOpenAI

from app.core.llm.base import LLMAuthenticationError, LLMBadRequestError
from app.core.llm.chat_completion_provider import ChatCompletionProvider, SdkErrorTypes
from app.core.settings import OPENAI_MODELS, settings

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
        model = model or settings.openai_model
        # Checked before the client is built, so a retired model never sends a request.
        if model not in OPENAI_MODELS:
            raise LLMBadRequestError(
                f"OpenAI model {model!r} is not supported. Use one of {sorted(OPENAI_MODELS)}."
            )
        super().__init__(
            provider_name="openai",
            model=model,
            client=client or self._build_client(api_key),
            max_output_tokens=max_output_tokens or settings.llm_max_output_tokens,
            sdk_errors=_SDK_ERRORS,
        )

    def _output_limit_kwargs(self) -> dict[str, Any]:
        # gpt-6-luna refuses max_tokens; this cap also counts reasoning tokens.
        return {"max_completion_tokens": self._max_output_tokens}

    def _extra_create_kwargs(self) -> dict[str, Any]:
        # Reasoning is on by default: off keeps cost and speed like the old models.
        return {"reasoning_effort": "none"}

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
