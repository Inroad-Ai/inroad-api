"""arq job: sends a draft at the time the user scheduled it."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from app.core.errors import AppError
from app.db.session import async_session_factory
from app.services import outreach_scheduling

logger = logging.getLogger(__name__)


async def send_scheduled_job(
    ctx: dict[str, Any],
    user_id: str,
    goal_id: str,
    person_id: str,
    sequence_index: int,
    planned: str,
) -> bool:
    async with async_session_factory() as db:
        try:
            return await outreach_scheduling.send_due(
                db,
                user_id=UUID(user_id),
                goal_id=UUID(goal_id),
                person_id=UUID(person_id),
                sequence_index=sequence_index,
                planned=datetime.fromisoformat(planned),
            )
        except AppError as exc:
            # Never retried: a send that was refused stays a draft in Review.
            logger.warning("scheduled send refused: %s", exc.code)
            return False
