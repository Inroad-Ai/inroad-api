"""BaseLLMProvider backed by xAI's Grok, through its OpenAI-compatible
endpoint. Not to be confused with groq_provider.py: Groq is another company."""

from __future__ import annotations

import openai
from openai import AsyncOpenAI

from app.core.llm.base import LLMAuthenticationError, LLMError
from app.core.llm.chat_completion_provider import ChatCompletionProvider, SdkErrorTypes
from app.core.settings import settings

XAI_BASE_URL = "https://api.x.ai/v1"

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


class XaiProvider(ChatCompletionProvider):
    def __init__(
        self,
        *,
        model: str | None = None,
        client: AsyncOpenAI | None = None,
        max_output_tokens: int | None = None,
        api_key: str | None = None,
    ) -> None:
        super().__init__(
            provider_name="xai",
            model=model or settings.xai_model,
            client=client or self._build_client(api_key),
            max_output_tokens=max_output_tokens or settings.llm_max_output_tokens,
            sdk_errors=_SDK_ERRORS,
        )

    def _as_llm_error(self, exc: BaseException | None, attempts: int) -> LLMError:
        # xAI answers a wrong key with 400, so only its words tell it from a bad request.
        if (
            isinstance(exc, openai.BadRequestError)
            and "incorrect api key" in f"{exc} {exc.body}".lower()
        ):
            return LLMAuthenticationError("Model provider rejected the credential")
        return super()._as_llm_error(exc, attempts)

    @staticmethod
    def _build_client(api_key: str | None = None) -> AsyncOpenAI:
        key = api_key or settings.xai_api_key
        if not key:
            raise LLMAuthenticationError("XAI_API_KEY is not set")
        return AsyncOpenAI(
            api_key=key,
            base_url=XAI_BASE_URL,
            timeout=settings.llm_timeout_seconds,
            # See ChatCompletionProvider._build_client's docstring: tenacity
            # is the one retry layer this project uses.
            max_retries=0,
        )
