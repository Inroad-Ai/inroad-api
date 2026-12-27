"""One short model call made inside a request, with the user's drafting model."""

from __future__ import annotations

import asyncio
import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.llm.base import (
    LLMError,
    LLMUserKeyRateLimitedError,
    LLMUserKeyRejectedError,
    LLMUserRequestRejectedError,
    SchemaT,
)
from app.services import llm_resolver

logger = logging.getLogger(__name__)

PURPOSE = "outreach_draft"
TIMEOUT_SECONDS = 30.0
# The user's own key: they have to see these to fix it.
_THEIRS = (LLMUserKeyRejectedError, LLMUserKeyRateLimitedError, LLMUserRequestRejectedError)


def data_line(text: str | None) -> str:
    """Text from outside on one line, so it can never close its DATA block."""
    return " ".join((text or "").split())


async def ask(db: AsyncSession, *, user_id: UUID, prompt: str, schema: type[SchemaT]) -> SchemaT:
    """The prompt is never logged: it can hold what the user pasted or noted."""
    try:
        resolved = await llm_resolver.resolve_provider(db, user_id=user_id, purpose=PURPOSE)
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                return await resolved.provider.generate_structured(prompt, schema)
        finally:
            await resolved.aclose()
    except _THEIRS:
        raise
    except (LLMError, TimeoutError) as exc:
        logger.warning("meet people model call failed: %s", type(exc).__name__)
        raise AppError(
            "model_unavailable",
            "The writing model did not answer. Try again in a moment.",
            status_code=503,
        ) from exc
