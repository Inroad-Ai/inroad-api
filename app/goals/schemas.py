from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

GoalStatus = Literal["active", "paused", "done"]


class GoalCreate(BaseModel):
    journey: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=120)
    # Fields the person set on top of the profile facts the journey copies.
    intent: dict[str, Any] = Field(default_factory=dict)


class GoalUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    intent: dict[str, Any] | None = None


class GoalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    journey: str
    title: str
    intent: dict[str, Any]
    intent_version: int
    status: GoalStatus
    priority: int = 0
    created_at: datetime
    updated_at: datetime


class GoalListOut(BaseModel):
    items: list[GoalOut]
    max_active: int


class GoalOrder(BaseModel):
    """Goal ids, most important first; the user's other goals keep their order after them."""

    goal_ids: list[uuid.UUID] = Field(max_length=20)


class RunCreate(BaseModel):
    kind: str = Field(min_length=1, max_length=60)
