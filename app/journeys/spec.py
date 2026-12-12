from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel


@dataclass(frozen=True)
class JourneySpec:
    """Everything the goals core knows about a journey. A journey is added by
    writing its package and one line in registry.JOURNEYS, nothing else.

    `pipelines` maps each run kind to the arq job that runs it; every such job
    is called as job(ctx, run_id, user_id, goal_id)."""

    key: str
    label: str
    intent_model: type[BaseModel]
    # Profile facts copied into the goal's intent when it is created.
    profile_fields: tuple[str, ...]
    run_kinds: tuple[str, ...]
    pipelines: Mapping[str, str]
    router: APIRouter | None = None
    snapshot_builder: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None
    schedules: tuple[Any, ...] = field(default_factory=tuple)
