"""Logic for a user's per-purpose LLM assignments: which provider and model
a feature should use. The key itself lives in the connections table; an
assignment only points at a provider the user has already connected."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.llm.provider import default_model_for, models_for, user_key_providers
from app.db import llm_assignments as llm_assignments_db
from app.models.llm_assignment import LLMAssignment
from app.schemas.llm import LLMModelsOut, LLMProviderModels
from app.services.connectors import connections as connections_service


async def list_assignments(db: AsyncSession, *, user_id: UUID) -> list[LLMAssignment]:
    return await llm_assignments_db.list_assignments(db, user_id=user_id)


def list_models() -> LLMModelsOut:
    return LLMModelsOut(
        providers=[
            LLMProviderModels(
                provider=provider, models=models_for(provider), default=default_model_for(provider)
            )
            for provider in user_key_providers()
        ]
    )


async def set_assignment(
    db: AsyncSession, *, user_id: UUID, purpose: str, provider: str, model: str | None
) -> LLMAssignment:
    """Refuses an assignment to a provider the user hasn't connected: an
    assignment pointing at a key that isn't there would just fall back to the
    platform default, which is not what the user asked for."""
    allowed = models_for(provider)
    if model is not None and model not in allowed:
        raise AppError(
            "llm_model_not_supported",
            f"{model} is not available. Choose one of: {', '.join(allowed)}",
            status_code=422,
        )
    key = await connections_service.get_decrypted_key(db, user_id=user_id, provider=provider)
    if not key:
        raise AppError(
            "provider_not_connected",
            f"Connect a {provider} API key before assigning it to {purpose}",
            status_code=422,
        )
    return await llm_assignments_db.upsert_assignment(
        db,
        user_id=user_id,
        purpose=purpose,
        provider=provider,
        model=model or default_model_for(provider),
    )


async def clear_assignment(db: AsyncSession, *, user_id: UUID, purpose: str) -> None:
    deleted = await llm_assignments_db.delete_assignment(db, user_id=user_id, purpose=purpose)
    if not deleted:
        raise AppError("assignment_not_found", f"No LLM assignment for {purpose}", status_code=404)
