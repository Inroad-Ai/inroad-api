"""The call with a customer and what they decided. Mounted on the founder's
outreach router (/api/goals/{goal_id}/founder)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_WRITE_PER_USER
from app.db.session import get_db
from app.journeys.founder import meetings
from app.pipelines.founder_customers.schemas.calls import (
    FounderCallOut,
    FounderCallSummary,
    FounderDealIn,
)
from app.schemas.meeting import Meeting, MeetingIn, OutcomeIn, PrepIn, Summary, SummaryIn
from app.services.meetings import core

router = APIRouter()
_PAID = [Depends(limit_by_user(FOUNDER_WRITE_PER_USER))]
_ONE = "/customers/{person_id}"


@router.get("/calls", response_model=list[FounderCallSummary])
async def list_calls(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[FounderCallSummary]:
    """Customers with a call or a decision, for the deals board."""
    return await meetings.calls(db, user_id=user_id, goal_id=goal_id)


@router.get(f"{_ONE}/call", response_model=FounderCallOut)
async def get_call(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderCallOut:
    return await meetings.page(db, user_id=user_id, goal_id=goal_id, person_id=person_id)


@router.put(f"{_ONE}/meeting", response_model=Meeting)
async def put_meeting(
    goal_id: UUID,
    person_id: UUID,
    body: MeetingIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Meeting:
    found = await meetings.find(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await core.plan(db, person=found.person, body=body)


@router.delete(f"{_ONE}/meeting", status_code=204)
async def delete_meeting(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    found = await meetings.find(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    await core.remove(db, person=found.person)
    return Response(status_code=204)


@router.post(f"{_ONE}/meeting/prep", response_model=Meeting, dependencies=_PAID)
async def post_prep(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Meeting:
    found = await meetings.find(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await meetings.prepare(db, found=found)


@router.put(f"{_ONE}/meeting/prep", response_model=Meeting)
async def put_prep(
    goal_id: UUID,
    person_id: UUID,
    body: PrepIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Meeting:
    found = await meetings.find(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await core.change_prep(db, person=found.person, body=body)


@router.post(f"{_ONE}/meeting/summary", response_model=Summary, dependencies=_PAID)
async def post_summary(
    goal_id: UUID,
    person_id: UUID,
    body: SummaryIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Summary:
    found = await meetings.find(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await core.summarise(db, person=found.person, notes=body.notes)


@router.put(f"{_ONE}/meeting/outcome", response_model=Meeting)
async def put_outcome(
    goal_id: UUID,
    person_id: UUID,
    body: OutcomeIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Meeting:
    found = await meetings.find(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await core.record_outcome(db, person=found.person, body=body)


@router.put(f"{_ONE}/result", response_model=FounderCallOut)
async def put_result(
    goal_id: UUID,
    person_id: UUID,
    body: FounderDealIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderCallOut:
    """ "won" moves the customer to closed and takes back emails still waiting."""
    return await meetings.decide(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, body=body
    )


@router.delete(f"{_ONE}/result", status_code=204)
async def delete_result(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await meetings.undo(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return Response(status_code=204)
