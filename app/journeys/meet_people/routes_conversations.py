"""Meetings and replies for one person of a meet people goal. Mounted on the
journey's router (routes.py)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import MEET_PEOPLE_WRITE_PER_USER
from app.db.session import get_db
from app.journeys.meet_people import service
from app.pipelines.meet_people.schemas.conversations import (
    AnswerIn,
    Meeting,
    MeetingIn,
    MessageChangeIn,
    NotNowIn,
    OutcomeIn,
    PrepIn,
    Reply,
    ReplyIn,
    Summary,
    SummaryIn,
)
from app.pipelines.meet_people.schemas.goal import Proposed
from app.pipelines.meet_people.schemas.meet import MeetPerson
from app.pipelines.meet_people.services import answers, conversations, not_now, runs, writing

router = APIRouter(prefix="/people/{person_id}")
_PAID = [Depends(limit_by_user(MEET_PEOPLE_WRITE_PER_USER))]


@router.put("/meeting", response_model=Meeting)
async def put_meeting(
    goal_id: UUID,
    person_id: UUID,
    body: MeetingIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Meeting:
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await conversations.plan(db, person=person, body=body)


@router.delete("/meeting", status_code=204)
async def delete_meeting(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    await conversations.remove(db, person=person)
    return Response(status_code=204)


@router.post("/meeting/prep", response_model=Meeting, dependencies=_PAID)
async def post_prep(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Meeting:
    goal, person = await service.meet_person(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    return await conversations.prepare(db, goal=goal, person=person)


@router.put("/meeting/prep", response_model=Meeting)
async def put_prep(
    goal_id: UUID,
    person_id: UUID,
    body: PrepIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Meeting:
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await conversations.change_prep(db, person=person, body=body)


@router.post("/meeting/summary", response_model=Summary, dependencies=_PAID)
async def post_summary(
    goal_id: UUID,
    person_id: UUID,
    body: SummaryIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Summary:
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await conversations.summarise(db, person=person, notes=body.notes)


@router.put("/meeting/outcome", response_model=Meeting)
async def put_outcome(
    goal_id: UUID,
    person_id: UUID,
    body: OutcomeIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Meeting:
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await conversations.record_outcome(db, person=person, body=body)


@router.post("/reply", response_model=Reply, dependencies=_PAID)
async def post_reply(
    goal_id: UUID,
    person_id: UUID,
    body: ReplyIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Reply:
    goal, person = await service.meet_person(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    return await conversations.reply(db, goal=goal, person=person, body=body)


@router.put("/answer", response_model=MeetPerson)
async def put_answer(
    goal_id: UUID,
    person_id: UUID,
    body: AnswerIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetPerson:
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    await answers.change(db, person=person, body=body)
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await runs.one_person(db, person=person)


@router.delete("/answer", status_code=204)
async def delete_answer(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    await answers.remove(db, person=person)
    return Response(status_code=204)


@router.put("/not-now", response_model=MeetPerson)
async def put_not_now(
    goal_id: UUID,
    person_id: UUID,
    body: NotNowIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetPerson:
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    paused = await not_now.pause(db, person=person, ask_again_on=body.ask_again_on)
    return await runs.one_person(db, person=paused)


@router.delete("/not-now", response_model=MeetPerson)
async def delete_not_now(
    goal_id: UUID,
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetPerson:
    _, person = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    resumed = await not_now.resume(db, person=person)
    return await runs.one_person(db, person=resumed)


@router.post("/message/change", response_model=Proposed, dependencies=_PAID)
async def change_message(
    goal_id: UUID,
    person_id: UUID,
    body: MessageChangeIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Proposed:
    goal, _ = await service.meet_person(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    return await writing.change_message(
        db, user_id=user_id, goal=goal, person_id=person_id, body=body
    )
