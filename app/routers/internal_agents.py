"""/internal/v1: the user-scoped tools inroad-agents calls, with its A-03
service token (audience inroad-api). Never reachable with a user's JWT.
HTTP only; see services/agent_tools.py."""

from __future__ import annotations

import logging
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.inbound_auth.dependencies import agents_caller
from app.core.inbound_auth.service_auth import ServiceScope
from app.db.session import get_db
from app.goals.schemas import GoalCreate
from app.schemas.agents import (
    CompanyBrief,
    CompanyStatusList,
    DraftIn,
    DraftsIn,
    DraftsStarted,
    GoalBrief,
    GoalCreateIn,
    GoalOrderIn,
    LLMChoiceOut,
    MatchesIn,
    PeopleIn,
    PeopleOutcomes,
    QuietThreadOut,
    QuietThreads,
    ReachOutDomain,
    ResearchProgress,
    ResearchQueued,
    ResearchStarted,
    RunFinishIn,
    SavedIds,
    SendIn,
    SentOut,
    UserContext,
)
from app.services import (
    agent_capability,
    agent_reach_out,
    agent_research,
    agent_sending,
    agent_tools,
)

router = APIRouter(prefix="/internal/v1", tags=["internal-agents"], include_in_schema=False)

logger = logging.getLogger(__name__)

NO_CAPABILITY = AppError(
    "capability_required", "No live turn or handed-off run for this user.", status_code=403
)


async def _capability(
    user_id: UUID, x_inroad_capability: str | None = Header(default=None)
) -> None:
    """A service token says the caller is inroad-agents; the capability says a
    person started this work, for this user."""
    if not await agent_capability.allows(x_inroad_capability, user_id):
        raise NO_CAPABILITY


_read = [Depends(agents_caller(ServiceScope.TOOLS_READ)), Depends(_capability)]
_write = [Depends(agents_caller(ServiceScope.TOOLS_WRITE)), Depends(_capability)]
_keys = [Depends(agents_caller(ServiceScope.LLM_KEYS)), Depends(_capability)]
_PURPOSE = r"^agent_(concierge|planner|writer|reader)$"


@router.get("/users/{user_id}/context", response_model=UserContext, dependencies=_read)
async def context(user_id: UUID, db: AsyncSession = Depends(get_db)) -> UserContext:
    return await agent_tools.context(db, user_id=user_id)


@router.get("/users/{user_id}/llm/{purpose}", response_model=LLMChoiceOut, dependencies=_keys)
async def llm_choice(
    user_id: UUID, purpose: str = Path(..., pattern=_PURPOSE), db: AsyncSession = Depends(get_db)
) -> LLMChoiceOut:
    choice = await agent_tools.llm_choice(db, user_id=user_id, purpose=purpose)
    if choice.source == "user":
        # Audit: which user's key left this service, for which purpose. Never the key.
        logger.info(
            "agents.user_key_read",
            extra={"extra_fields": {"user_id": str(user_id), "purpose": purpose}},
        )
    return choice


@router.post(
    "/users/{user_id}/llm/{purpose}/rejected",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=_write,
)
async def llm_key_rejected(
    user_id: UUID, purpose: str = Path(..., pattern=_PURPOSE), db: AsyncSession = Depends(get_db)
) -> Response:
    await agent_tools.key_rejected(db, user_id=user_id, purpose=purpose)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/users/{user_id}/goals",
    response_model=GoalBrief,
    status_code=status.HTTP_201_CREATED,
    dependencies=_write,
)
async def create_goal(
    user_id: UUID, body: GoalCreateIn, db: AsyncSession = Depends(get_db)
) -> GoalBrief:
    return await agent_tools.create_goal(
        db, user_id=user_id, body=GoalCreate.model_validate(body.model_dump())
    )


@router.post(
    "/users/{user_id}/goals/order", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write
)
async def reorder_goals(
    user_id: UUID, body: GoalOrderIn, db: AsyncSession = Depends(get_db)
) -> Response:
    await agent_tools.reorder_goals(db, user_id=user_id, goal_ids=body.goal_ids)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/users/{user_id}/goals/{goal_id}/matches", response_model=SavedIds, dependencies=_write
)
async def save_matches(
    user_id: UUID, goal_id: UUID, body: MatchesIn, db: AsyncSession = Depends(get_db)
) -> SavedIds:
    ids = await agent_tools.save_matches(db, user_id=user_id, goal_id=goal_id, body=body)
    return SavedIds(company_ids=ids)


@router.post(
    "/users/{user_id}/goals/{goal_id}/drafts", response_model=DraftsStarted, dependencies=_write
)
async def draft_today(
    user_id: UUID, goal_id: UUID, body: DraftsIn, db: AsyncSession = Depends(get_db)
) -> DraftsStarted:
    started = await agent_tools.draft_today(
        db, user_id=user_id, goal_id=goal_id, limit=body.limit, domains=body.domains
    )
    return DraftsStarted(started=started)


@router.post(
    "/users/{user_id}/goals/{goal_id}/research", response_model=ResearchQueued, dependencies=_write
)
async def request_research(
    user_id: UUID, goal_id: UUID, body: PeopleIn, db: AsyncSession = Depends(get_db)
) -> ResearchQueued:
    queued = await agent_research.request(
        db, user_id=user_id, goal_id=goal_id, domains=body.domains
    )
    return ResearchQueued(queued=queued)


@router.post(
    "/users/{user_id}/goals/{goal_id}/people", response_model=PeopleOutcomes, dependencies=_write
)
async def find_people(
    user_id: UUID, goal_id: UUID, body: PeopleIn, db: AsyncSession = Depends(get_db)
) -> PeopleOutcomes:
    items = await agent_tools.find_people(
        db, user_id=user_id, goal_id=goal_id, domains=body.domains
    )
    return PeopleOutcomes(items=items)


@router.post(
    "/users/{user_id}/goals/{goal_id}/companies/research",
    response_model=ResearchStarted,
    dependencies=_write,
)
async def start_company_research(
    user_id: UUID, goal_id: UUID, body: ReachOutDomain, db: AsyncSession = Depends(get_db)
) -> ResearchStarted:
    return await agent_reach_out.start_research(
        db, user_id=user_id, goal_id=goal_id, domain=body.domain
    )


@router.get(
    "/users/{user_id}/goals/{goal_id}/companies/research",
    response_model=ResearchProgress,
    dependencies=_read,
)
async def company_research_progress(
    user_id: UUID,
    goal_id: UUID,
    domain: str = Query(min_length=3, max_length=253),
    db: AsyncSession = Depends(get_db),
) -> ResearchProgress:
    return await agent_reach_out.research_status(
        db, user_id=user_id, goal_id=goal_id, domain=domain
    )


@router.get(
    "/users/{user_id}/goals/{goal_id}/companies/brief",
    response_model=CompanyBrief,
    dependencies=_read,
)
async def company_brief(
    user_id: UUID,
    goal_id: UUID,
    domain: str = Query(min_length=3, max_length=253),
    db: AsyncSession = Depends(get_db),
) -> CompanyBrief:
    return await agent_reach_out.brief(db, user_id=user_id, goal_id=goal_id, domain=domain)


@router.post(
    "/users/{user_id}/goals/{goal_id}/people/{person_id}/drafts",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=_write,
)
async def save_person_draft(
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    body: DraftIn,
    db: AsyncSession = Depends(get_db),
) -> Response:
    await agent_reach_out.save_draft(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        subject=body.subject,
        body=body.body,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/users/{user_id}/goals/{goal_id}/companies/status",
    response_model=CompanyStatusList,
    dependencies=_read,
)
async def company_status(
    user_id: UUID,
    goal_id: UUID,
    domain: list[str] = Query(default_factory=list, max_length=20),
    db: AsyncSession = Depends(get_db),
) -> CompanyStatusList:
    items = await agent_tools.company_status(db, user_id=user_id, goal_id=goal_id, domains=domain)
    return CompanyStatusList(items=items)


@router.post(
    "/runs/{run_id}/finish",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(agents_caller(ServiceScope.TOOLS_WRITE))],
)
async def finish_run(
    run_id: UUID,
    body: RunFinishIn,
    db: AsyncSession = Depends(get_db),
    x_inroad_capability: str | None = Header(default=None),
) -> Response:
    if not await agent_capability.allows(x_inroad_capability, body.user_id):
        raise NO_CAPABILITY
    await agent_tools.finish_run(
        db, user_id=body.user_id, run_id=run_id, status=body.status, error_code=body.error_code
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/users/{user_id}/goals/{goal_id}/people/{person_id}/send",
    response_model=SentOut,
    dependencies=_write,
)
async def send_approved(
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    body: SendIn,
    db: AsyncSession = Depends(get_db),
) -> SentOut:
    """Irreversible. Agents calls this only after the person approved this exact text."""
    sent = await agent_sending.send_approved(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=body.sequence_index,
        subject=body.subject,
        body=body.body,
    )
    return SentOut(message_id=sent.message_id, thread_id=sent.thread_id)


@router.get(
    "/users/{user_id}/goals/{goal_id}/quiet-threads",
    response_model=QuietThreads,
    dependencies=_read,
)
async def quiet_threads(
    user_id: UUID,
    goal_id: UUID,
    days: int = Query(default=7, ge=1, le=60),
    db: AsyncSession = Depends(get_db),
) -> QuietThreads:
    found = await agent_sending.quiet_threads(
        db, user_id=user_id, goal_id=goal_id, quiet_for=timedelta(days=days)
    )
    return QuietThreads(items=[QuietThreadOut.model_validate(t.__dict__) for t in found])
