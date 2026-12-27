"""Request and response shapes for per-user LLM key assignments. No field
here ever carries an API key: keys are write-only, stored through the
connections routes and never read back out (see schemas/connection.py)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# The request-scoped purposes a user may redirect to their own key. Matches
# the CHECK in models/llm_assignment.py.
LLMPurpose = Literal[
    "outreach_draft", "agent_concierge", "agent_planner", "agent_writer", "agent_reader"
]

# Providers a user may bring a key for. A subset of the platform providers:
# claude has no per-user path yet.
LLMAssignmentProvider = Literal["openai", "groq", "modelscope", "gemini"]


class LLMAssignmentUpsert(BaseModel):
    provider: LLMAssignmentProvider
    # Must be one of the models GET /api/settings/llm/models lists for this
    # provider. Omitted means the model the platform itself runs on it.
    model: str | None = Field(default=None, min_length=1, max_length=200)


class LLMProviderModels(BaseModel):
    provider: LLMAssignmentProvider
    models: list[str]
    default: str


class LLMModelsOut(BaseModel):
    providers: list[LLMProviderModels]


class LLMAssignmentOut(BaseModel):
    # protected_namespaces=() silences pydantic's warning about the `model`
    # field clashing with its model_ namespace; the name is the product term.
    model_config = ConfigDict(from_attributes=True, protected_namespaces=())

    purpose: str
    provider: str
    model: str
    created_at: datetime
    updated_at: datetime
