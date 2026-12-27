"""Connections, the introduction and the choosing rules of a meet people goal.
Mounted on the journey's router (routes.py)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import MEET_PEOPLE_WRITE_PER_USER
from app.db.session import get_db
from app.journeys.meet_people import service
from app.pipelines.meet_people.schemas.goal import (
    Choosing,
    ChoosingIn,
    ChoosingPreview,
    ChoosingPreviewIn,
    Connections,
    Introduction,
    IntroductionChangeIn,
    IntroductionIn,
    Proposed,
    Writing,
    WritingPreview,
    WritingPreviewIn,
)
from app.pipelines.meet_people.schemas.knows import GuessAnswerIn, Knows
from app.pipelines.meet_people.schemas.meet import JustMissed, MeetPerson
from app.pipelines.meet_people.services import (
    choosing,
    choosing_preview,
    connections,
    introduction,
    just_missed,
    knows,
    runs,
    writing,
)

router = APIRouter()


@router.get("/connections", response_model=Connections)
async def get_connections(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Connections:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await connections.read(db, user_id=user_id, goal_id=goal_id)


@router.get("/introduction", response_model=Introduction)
async def get_introduction(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Introduction:
    goal = await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await introduction.read(db, user_id=user_id, goal=goal)


@router.post(
    "/introduction/write",
    response_model=Introduction,
    dependencies=[Depends(limit_by_user(MEET_PEOPLE_WRITE_PER_USER))],
)
async def write_introduction(
    goal_id: UUID,
    replace: bool = Query(default=False, description="Also replace the lengths you edited."),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Introduction:
    goal = await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await introduction.write(db, user_id=user_id, goal=goal, replace=replace)


@router.put("/introduction", response_model=Introduction)
async def put_introduction(
    goal_id: UUID,
    body: IntroductionIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Introduction:
    goal = await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await introduction.edit(db, user_id=user_id, goal=goal, body=body)


@router.post(
    "/introduction/change",
    response_model=Proposed,
    dependencies=[Depends(limit_by_user(MEET_PEOPLE_WRITE_PER_USER))],
)
async def change_introduction(
    goal_id: UUID,
    body: IntroductionChangeIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Proposed:
    goal = await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await introduction.change(db, user_id=user_id, goal=goal, body=body)


@router.post("/choosing/preview", response_model=ChoosingPreview)
async def preview_choosing(
    goal_id: UUID,
    body: ChoosingPreviewIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ChoosingPreview:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await choosing_preview.preview(db, user_id=user_id, goal_id=goal_id, body=body)


@router.get("/choosing", response_model=Choosing)
async def get_choosing(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Choosing:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await choosing.read(db, user_id=user_id, goal_id=goal_id)


@router.put("/choosing", response_model=Choosing)
async def put_choosing(
    goal_id: UUID,
    body: ChoosingIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Choosing:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await choosing.change(db, user_id=user_id, goal_id=goal_id, body=body)


@router.get("/writing", response_model=Writing)
async def get_writing(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Writing:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await writing.read(db, user_id=user_id)


@router.post(
    "/writing/preview",
    response_model=WritingPreview,
    dependencies=[Depends(limit_by_user(MEET_PEOPLE_WRITE_PER_USER))],
)
async def preview_writing(
    goal_id: UUID,
    body: WritingPreviewIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> WritingPreview:
    goal = await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await writing.preview(db, user_id=user_id, goal=goal, body=body)


@router.get("/just-missed", response_model=list[JustMissed])
async def get_just_missed(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> list[JustMissed]:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await just_missed.read(db, user_id=user_id, goal_id=goal_id)


@router.post("/just-missed/{missed_id}/let-in", response_model=MeetPerson)
async def let_in(
    goal_id: UUID,
    missed_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MeetPerson:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    person = await just_missed.let_in(db, user_id=user_id, goal_id=goal_id, missed_id=missed_id)
    return await runs.one_person(db, person=person)


@router.get("/knows", response_model=Knows)
async def get_knows(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Knows:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await knows.read(db, user_id=user_id)


@router.post("/knows/guesses/{guess_id}", response_model=Knows)
async def answer_guess(
    goal_id: UUID,
    guess_id: str,
    body: GuessAnswerIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Knows:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await knows.answer_guess(db, user_id=user_id, guess_id=guess_id, answer=body.answer)


@router.delete("/knows/{fact_id}", response_model=Knows)
async def forget_fact(
    goal_id: UUID,
    fact_id: str,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Knows:
    await service.meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await knows.forget(db, user_id=user_id, fact_id=fact_id)
