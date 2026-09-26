"""Every pipeline node goes through this, so pipeline_steps' entry/exit-on-
success-or-failure behavior lives in one place rather than being reinvented
per node (code-standards' explicit rule for pipeline nodes)."""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, TypeVar
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import matching as matching_service

logger = logging.getLogger(__name__)


class HasPipelineContext(Protocol):
    """What logged_step needs from a node's state, regardless of whether
    that state is the graph's root CompanyMatchState or a Send fan-out's
    validated ResearchCandidateInput - both expose these two."""

    db: AsyncSession
    pipeline_run_id: UUID


StateT = TypeVar("StateT", bound=HasPipelineContext)


def _json_safe(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


def logged_step(
    step_name: str,
) -> Callable[
    [Callable[[StateT], Awaitable[dict[str, Any]]]],
    Callable[[StateT], Awaitable[dict[str, Any]]],
]:
    def decorator(
        fn: Callable[[StateT], Awaitable[dict[str, Any]]],
    ) -> Callable[[StateT], Awaitable[dict[str, Any]]]:
        @functools.wraps(fn)
        async def wrapper(state: StateT) -> dict[str, Any]:
            step = await matching_service.start_pipeline_step(
                state.db, pipeline_run_id=state.pipeline_run_id, step_name=step_name
            )
            try:
                result = await fn(state)
            except Exception as exc:  # noqa: BLE001 - recorded, then re-raised, never swallowed
                await matching_service.finish_pipeline_step(
                    state.db,
                    step_id=step.id,
                    status="failed",
                    error=f"{type(exc).__name__}: {exc}",
                )
                logger.warning("step %s failed: %s", step_name, exc)
                raise
            await matching_service.finish_pipeline_step(
                state.db, step_id=step.id, status="succeeded", output=_json_safe(result)
            )
            return result

        return wrapper

    return decorator
