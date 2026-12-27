from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.journeys.job_seeker.scope import selected_goal_id
from app.outreach_auto import db
from app.outreach_auto.schemas import SendLogList, SendLogOut

router = APIRouter(prefix="/outreach/auto-log", tags=["outreach"])


@router.get("", response_model=SendLogList)
async def list_auto_log(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    session: AsyncSession = Depends(get_db),
) -> SendLogList:
    """What automatic sending did for this goal and why, newest first."""
    rows, total = await db.list_log(
        session, user_id=user_id, goal_id=goal_id, limit=limit, offset=offset
    )
    named = await db.people_named(session, user_id=user_id, person_ids=[r.person_id for r in rows])
    items = []
    for row in rows:
        item = SendLogOut.model_validate(row)
        item.person_name, item.email = named.get(row.person_id, (None, None))
        items.append(item)
    return SendLogList(items=items, total=total)
