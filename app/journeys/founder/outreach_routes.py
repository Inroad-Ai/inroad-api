from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.journeys.founder import (
    outreach,
    routes_fit,
    routes_meetings,
    routes_reminders,
    routes_replies,
    routes_reply_send,
    routes_reports,
    routes_writing,
)
from app.pipelines.founder_customers.schemas.outreach import (
    FounderContactEmailIn,
    FounderContactIn,
    FounderContactOut,
)

router = APIRouter(prefix="/api/goals/{goal_id}/founder", tags=["founder"])
router.include_router(routes_fit.router)
router.include_router(routes_replies.router)
router.include_router(routes_meetings.router)
router.include_router(routes_reports.router)
router.include_router(routes_writing.router)
router.include_router(routes_reply_send.router)
router.include_router(routes_reminders.router)


@router.post("/products/{product_id}/outreach", response_model=FounderContactOut)
async def start_contact(
    goal_id: UUID,
    product_id: UUID,
    body: FounderContactIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderContactOut:
    """Saves the customer as a person to write to. No message is written and
    nothing is sent; asking again for the same customer returns the same one."""
    return await outreach.start_contact(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        run_id=body.run_id,
        rank=body.rank,
        name=body.name,
        company_key=body.company_key,
    )


@router.get("/outreach", response_model=list[FounderContactOut])
async def list_contacts(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[FounderContactOut]:
    """Every customer of the goal the founder started to write to, all
    products, newest first."""
    return await outreach.list_contacts(db, user_id=user_id, goal_id=goal_id)


@router.patch("/outreach/{person_id}", response_model=FounderContactOut)
async def set_contact_email(
    goal_id: UUID,
    person_id: UUID,
    body: FounderContactEmailIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderContactOut:
    """An address the founder typed: kept as unverified, so sending needs the
    usual second click."""
    return await outreach.set_email(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, email=str(body.email)
    )
