"""/internal/v1: the user-scoped tools inroad-agents calls, with its A-03
service token (audience inroad-api). Never reachable with a user's JWT.
HTTP only; see services/agent_tools.py."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import credits
from app.core.errors import AppError
from app.core.inbound_auth.dependencies import agents_caller
from app.core.inbound_auth.service_auth import ServiceScope
from app.core.llm.base import BaseLLMProvider
from app.core.rate_limit import enforce
from app.core.rate_limit_policies import PROFILE_LINK_PER_USER
from app.db.session import get_db
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.founder_customers.services import agent_stages
from app.pipelines.job_seeker.services import agent_search
from app.pipelines.meet_people.services import agent_stage as meet_stage
from app.routers.onboarding import get_link_resume_provider, get_link_site_provider
from app.schemas.agents import (
    AgentRunOut,
    CompanyBrief,
    CompanyStatusList,
    DraftIn,
    DraftsIn,
    DraftsStarted,
    FreshContactOut,
    FreshContacts,
    GoalBrief,
    GoalCreateIn,
    GoalOrderIn,
    GoalResults,
    GoalUpdateIn,
    JobSearchRunOut,
    LLMChoiceOut,
    MatchesIn,
    OutreachBrief,
    OutreachStartIn,
    OutreachSubmitIn,
    OutreachSubmitted,
    PeopleFoundIn,
    PeopleFoundOut,
    PeopleIn,
    PeopleOutcomes,
    ProfileBrief,
    ProfileDetailsIn,
    ProfileLookIn,
    QuietThreadOut,
    QuietThreads,
    ReachOutDomain,
    ResearchProgress,
    ResearchQueued,
    ResearchStarted,
    RunFinishIn,
    SavedIds,
    SearchPreferencesIn,
    SearchPreferencesOut,
    SendIn,
    SentOut,
    UserContext,
)
from app.schemas.outreach import OutreachDraftRunResult
from app.schemas.pipeline import PipelineRunOut
from app.schemas.profile_found import FoundDecisionIn, ProfileFoundOut
from app.services import (
    agent_capability,
    agent_founder_brief,
    agent_outreach,
    agent_people,
    agent_reach_out,
    agent_research,
    agent_results,
    agent_sending,
    agent_tailor,
    agent_tools,
    profile_found,
)
from app.services import outreach as outreach_service
from app.utils.http_client import get_client, get_public_web_client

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
# The same callers, for the other internal routers.
READ, WRITE = _read, _write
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


@router.patch("/users/{user_id}/goals/{goal_id}", response_model=GoalBrief, dependencies=_write)
async def update_goal(
    user_id: UUID, goal_id: UUID, body: GoalUpdateIn, db: AsyncSession = Depends(get_db)
) -> GoalBrief:
    return await agent_tools.update_goal(db, user_id=user_id, goal_id=goal_id, body=body)


@router.patch(
    "/users/{user_id}/search-preferences", response_model=SearchPreferencesOut, dependencies=_write
)
async def update_search_preferences(
    user_id: UUID, body: SearchPreferencesIn, db: AsyncSession = Depends(get_db)
) -> SearchPreferencesOut:
    return await agent_tools.update_search_preferences(db, user_id=user_id, body=body)


@router.post("/users/{user_id}/profile-found", response_model=ProfileFoundOut, dependencies=_write)
async def profile_found_look(
    user_id: UUID,
    body: ProfileLookIn,
    db: AsyncSession = Depends(get_db),
    site_provider: BaseLLMProvider | None = Depends(get_link_site_provider),
    resume_provider: BaseLLMProvider | None = Depends(get_link_resume_provider),
) -> ProfileFoundOut:
    if body.url is None:
        return await agent_tools.profile_found_for_ask(db, user_id=user_id)
    # Reading a page can cost a model call: the same allowance as pasting it on the profile.
    await enforce(PROFILE_LINK_PER_USER, str(user_id))
    return await profile_found.add_link(
        db,
        user_id=user_id,
        url=body.url,
        github_http=get_client(),
        web_http=get_public_web_client(),
        site_provider=site_provider,
        resume_provider=resume_provider,
    )


@router.post(
    "/users/{user_id}/profile-found/decide",
    response_model=ProfileFoundOut,
    dependencies=_write,
)
async def profile_found_accept(
    user_id: UUID, body: FoundDecisionIn, db: AsyncSession = Depends(get_db)
) -> ProfileFoundOut:
    decided = await profile_found.decide(
        db, user_id=user_id, accept=body.accept, dismiss=body.dismiss
    )
    return decided.found


@router.patch("/users/{user_id}/profile-details", response_model=ProfileBrief, dependencies=_write)
async def update_profile_details(
    user_id: UUID, body: ProfileDetailsIn, db: AsyncSession = Depends(get_db)
) -> ProfileBrief:
    """Field details the person approved in chat."""
    return await agent_tools.update_profile_details(db, user_id=user_id, body=body)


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
    "/users/{user_id}/goals/{goal_id}/plans/{plan_id}/charge",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=_write,
)
async def charge_plan(
    user_id: UUID, goal_id: UUID, plan_id: UUID, db: AsyncSession = Depends(get_db)
) -> Response:
    """Pays for a search agents runs without opening a run here. 402 when it cannot."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    await credits.charge_plan(db, user_id=user_id, journey=goal.journey, plan_id=plan_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/users/{user_id}/goals/{goal_id}/plans/{plan_id}/charge",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=_write,
)
async def give_back_plan(user_id: UUID, goal_id: UUID, plan_id: UUID) -> Response:
    """The search failed or stopped: gives back what it took."""
    await credits.give_back_plan(user_id, plan_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
    "/users/{user_id}/goals/{goal_id}/people/{person_id}/outreach/{sequence_index}",
    response_model=PipelineRunOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=_write,
)
async def start_outreach_draft(
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int = Path(ge=0, le=5),
    body: OutreachStartIn | None = None,
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    """Starts the same draft run a person starts from the app, so the agents get
    the evidence pack, the checker and the journey's writer instead of their own prompt."""
    run = await outreach_service.start_outreach_draft_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        angle=body.angle if body else "",
        # This route serves Ask's card: the person decides whether it goes.
        hold=True,
    )
    return PipelineRunOut.model_validate(run)


@router.get(
    "/users/{user_id}/goals/{goal_id}/people/{person_id}/outreach/runs/{run_id}",
    response_model=OutreachDraftRunResult,
    dependencies=_read,
)
async def outreach_draft_run(
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    run_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> OutreachDraftRunResult:
    return await outreach_service.get_outreach_draft_run(
        db, user_id=user_id, person_id=person_id, run_id=run_id, goal_id=goal_id
    )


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


async def _founder_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID) -> None:
    run = await agent_tools.handed_off_run(db, user_id=user_id, run_id=run_id)
    if run.goal_id != goal_id or run.kind != "founder_customers":
        raise agent_tools.RUN_NOT_HANDED_OFF


@router.post(
    "/users/{user_id}/goals/{goal_id}/founder/runs/{run_id}/stages/{stage}",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=_write,
)
async def start_founder_stage(
    user_id: UUID, goal_id: UUID, run_id: UUID, stage: str, db: AsyncSession = Depends(get_db)
) -> dict[str, str]:
    await _founder_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    await agent_stages.start(user_id=user_id, run_id=run_id, stage=stage)
    return {"stage": stage, "status": "queued"}


@router.get(
    "/users/{user_id}/goals/{goal_id}/founder/runs/{run_id}/stages/{stage}",
    dependencies=_read,
)
async def founder_stage_status(
    user_id: UUID, goal_id: UUID, run_id: UUID, stage: str, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    await _founder_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    return await agent_stages.status(run_id=run_id, stage=stage)


@router.post(
    "/users/{user_id}/goals/{goal_id}/founder/runs/{run_id}/result",
    dependencies=_write,
)
async def save_founder_result(
    user_id: UUID, goal_id: UUID, run_id: UUID, db: AsyncSession = Depends(get_db)
) -> dict[str, int]:
    await _founder_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    return await agent_stages.save(db, user_id=user_id, goal_id=goal_id, run_id=run_id)


@router.get(
    "/users/{user_id}/goals/{goal_id}/fresh-contacts",
    response_model=FreshContacts,
    dependencies=_read,
)
async def fresh_contacts(
    user_id: UUID,
    goal_id: UUID,
    limit: int = Query(default=3, ge=1, le=10),
    db: AsyncSession = Depends(get_db),
) -> FreshContacts:
    found = await agent_sending.fresh_contacts(db, user_id=user_id, goal_id=goal_id, limit=limit)
    return FreshContacts(items=[FreshContactOut.model_validate(c.__dict__) for c in found])


@router.get(
    "/users/{user_id}/goals/{goal_id}/companies/{company_id}/tailor-input",
    dependencies=_read,
)
async def tailor_input(
    user_id: UUID,
    goal_id: UUID,
    company_id: UUID,
    role: str | None = Query(default=None, max_length=300),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await agent_tailor.tailor_input(
        db, user_id=user_id, goal_id=goal_id, company_id=company_id, role=role
    )


@router.get("/users/{user_id}/goals/{goal_id}/founder/brief-input", dependencies=_read)
async def founder_brief_input(
    user_id: UUID, goal_id: UUID, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    return await agent_founder_brief.brief_input(db, user_id=user_id, goal_id=goal_id)


async def _job_search_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID) -> None:
    run = await agent_tools.handed_off_run(db, user_id=user_id, run_id=run_id)
    if run.goal_id != goal_id or run.kind != agent_search.KIND:
        raise agent_tools.RUN_NOT_HANDED_OFF


@router.post(
    "/users/{user_id}/goals/{goal_id}/job-seeker/runs",
    response_model=JobSearchRunOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=_write,
)
async def open_job_search_run(
    user_id: UUID, goal_id: UUID, db: AsyncSession = Depends(get_db)
) -> JobSearchRunOut:
    """A match run agents works on itself, for a search it was asked to start."""
    run = await agent_search.open_run(db, user_id=user_id, goal_id=goal_id)
    return JobSearchRunOut(run_id=run.id)


@router.post(
    "/users/{user_id}/goals/{goal_id}/job-seeker/runs/{run_id}/stages/{stage}",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=_write,
)
async def start_job_search_stage(
    user_id: UUID, goal_id: UUID, run_id: UUID, stage: str, db: AsyncSession = Depends(get_db)
) -> dict[str, str]:
    await _job_search_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    await agent_search.start(user_id=user_id, run_id=run_id, stage=stage)
    return {"stage": stage, "status": "queued"}


@router.get(
    "/users/{user_id}/goals/{goal_id}/job-seeker/runs/{run_id}/stages/{stage}",
    dependencies=_read,
)
async def job_search_stage_status(
    user_id: UUID, goal_id: UUID, run_id: UUID, stage: str, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    await _job_search_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    return await agent_search.status(run_id=run_id, stage=stage)


@router.post(
    "/users/{user_id}/goals/{goal_id}/founder/runs",
    response_model=AgentRunOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=_write,
)
async def open_founder_run(
    user_id: UUID, goal_id: UUID, db: AsyncSession = Depends(get_db)
) -> AgentRunOut:
    """A customer search agents works on itself, for one it was asked to start."""
    run = await agent_stages.open_run(db, user_id=user_id, goal_id=goal_id)
    return AgentRunOut(run_id=run.id)


@router.post(
    "/users/{user_id}/goals/{goal_id}/meet-people/runs",
    response_model=AgentRunOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=_write,
)
async def open_meet_people_run(
    user_id: UUID,
    goal_id: UUID,
    words: MeetPeopleIntent | None = None,
    find_more: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
) -> AgentRunOut:
    """`words` says who to look for on a general goal; a meet people goal uses its own."""
    run = await meet_stage.open_run(
        db, user_id=user_id, goal_id=goal_id, find_more=find_more, words=words
    )
    return AgentRunOut(run_id=run.id)


async def _meet_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID) -> None:
    run = await agent_tools.handed_off_run(db, user_id=user_id, run_id=run_id)
    if run.goal_id != goal_id or run.kind != "meet_people_find":
        raise agent_tools.RUN_NOT_HANDED_OFF


@router.post(
    "/users/{user_id}/goals/{goal_id}/meet-people/runs/{run_id}/stages/search",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=_write,
)
async def start_meet_people_stage(
    user_id: UUID, goal_id: UUID, run_id: UUID, db: AsyncSession = Depends(get_db)
) -> dict[str, str]:
    await _meet_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    await meet_stage.start(user_id=user_id, run_id=run_id)
    return {"stage": "search", "status": "queued"}


@router.get(
    "/users/{user_id}/goals/{goal_id}/meet-people/runs/{run_id}/stages/search",
    dependencies=_read,
)
async def meet_people_stage_status(
    user_id: UUID, goal_id: UUID, run_id: UUID, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    await _meet_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    return await meet_stage.status(run_id=run_id)


@router.post(
    "/users/{user_id}/goals/{goal_id}/people-found",
    response_model=PeopleFoundOut,
    dependencies=_write,
)
async def people_found(
    user_id: UUID, goal_id: UUID, body: PeopleFoundIn, db: AsyncSession = Depends(get_db)
) -> PeopleFoundOut:
    saved = await agent_people.save_found(db, user_id=user_id, goal_id=goal_id, body=body)
    return PeopleFoundOut(saved=saved)


@router.get(
    "/users/{user_id}/goals/{goal_id}/results", response_model=GoalResults, dependencies=_read
)
async def goal_results(
    user_id: UUID, goal_id: UUID, db: AsyncSession = Depends(get_db)
) -> GoalResults:
    return await agent_results.results(db, user_id=user_id, goal_id=goal_id)


@router.get(
    "/users/{user_id}/goals/{goal_id}/people/{person_id}/outreach/{sequence_index}/brief",
    response_model=OutreachBrief,
    dependencies=_read,
)
async def outreach_brief(
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int = Path(ge=0, le=5),
    angle: str = Query(default="", max_length=500),
    db: AsyncSession = Depends(get_db),
) -> OutreachBrief:
    return await agent_outreach.brief(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        angle=angle,
    )


@router.post(
    "/users/{user_id}/goals/{goal_id}/people/{person_id}/outreach/{sequence_index}/submit",
    response_model=OutreachSubmitted,
    dependencies=_write,
)
async def submit_outreach(
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    body: OutreachSubmitIn,
    sequence_index: int = Path(ge=0, le=5),
    db: AsyncSession = Depends(get_db),
) -> OutreachSubmitted:
    """422 draft_rejected names the rule broken, so the writer can fix it."""
    return await agent_outreach.submit(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        body=body,
    )
