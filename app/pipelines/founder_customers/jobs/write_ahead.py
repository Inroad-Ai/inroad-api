from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.db.session import async_session_factory
from app.pipelines.founder_customers.services import founder_runs, write_ahead
from app.services import agent_handoff, llm_resolver

logger = logging.getLogger(__name__)


async def write_ahead_job(ctx: dict[str, Any], run_id: str, user_id: str) -> None:
    """Writes the first message to a saved search's best customers ahead of time.
    With inroad-agents writing drafts, a message written here would go unused."""
    if agent_handoff.enabled():
        return
    run_uuid, user_uuid = UUID(run_id), UUID(user_id)
    async with async_session_factory() as db:
        run = await pipeline_run_db.get_pipeline_run(db, user_id=user_uuid, run_id=run_uuid)
        if run is None or run.kind != founder_runs.KIND or run.goal_id is None or not run.subject:
            return
        view = await founder_runs.read_run(db, user_id=user_uuid, run=run)
        try:
            resolved = await llm_resolver.resolve_provider(
                db, user_id=user_uuid, purpose="outreach_draft"
            )
        except AppError:
            # A rejected key fails the founder's own draft with its message; nothing to do here.
            logger.info("write-ahead skipped for run %s: no usable model", run_id)
            return
        try:
            written = await write_ahead.write_ahead(
                db,
                user_id=user_uuid,
                goal_id=run.goal_id,
                product_id=UUID(run.subject),
                view=view,
                provider=resolved.provider,
            )
        finally:
            await resolved.aclose()
    logger.info("write-ahead for run %s: %d messages", run_id, written)
