"""Admin routes for agent observability. Every view of agent work is audited, and so is the
one thing that can be started: an evaluation."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_agent_observability import service
from app.admin_agent_observability.access import (
    require_agent_runs_access,
    require_evals_run_access,
)
from app.admin_agent_observability.schemas import (
    AgentCallDetail,
    AgentEvalComparison,
    AgentEvalRunDetail,
    AgentEvalRunPage,
    AgentEvalTrend,
    AgentFailurePage,
    AgentJudgeBatch,
    AgentJudgeModels,
    AgentJudgeModelsRequest,
    AgentJudgeSetup,
    AgentJudgeStart,
    AgentJudgeStarted,
    AgentPeoplePage,
    AgentPersonGoals,
    AgentRunPage,
    AgentRunTree,
    AgentThreadDetail,
    AgentThreadList,
    AgentUsage,
    AgentUserUsage,
)
from app.core.admin_auth import AdminActor, require_admin_write
from app.db.session import get_db

router = APIRouter(prefix="/admin/agent-observability", tags=["admin-agent-observability"])
_read = require_agent_runs_access
_run_evals = require_evals_run_access

StepStatus = Literal["running", "done", "failed", "skipped"]
CallStatus = Literal[
    "error", "rate_limited", "key_rejected", "invalid_output", "not_configured", "budget_exceeded"
]
GroupBy = Literal["journey", "model", "agent", "role", "day", "key_source", "kind"]

Limit = Query(default=25, ge=1, le=100)
# Thread keys are internal ids from inroad-agents, never shown in the panel.
ThreadKey = Path(max_length=200, pattern=r"^[A-Za-z0-9:_.-]+$")
Cursor = Query(default=None, max_length=200)
From = Query(default=None, alias="from")
To = Query(default=None, alias="to")


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.get("/runs", response_model=AgentRunPage)
async def list_runs(
    request: Request,
    kind: str | None = Query(default=None, max_length=60),
    journey: str | None = Query(default=None, max_length=60),
    status: StepStatus | None = None,
    user_id: UUID | None = None,
    thread_id: str | None = Query(default=None, max_length=200),
    created_from: datetime | None = From,
    created_to: datetime | None = To,
    limit: int = Limit,
    cursor: str | None = Cursor,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentRunPage:
    params = {
        "kind": kind,
        "journey": journey,
        "status": status,
        "user_id": str(user_id) if user_id else None,
        "thread_id": thread_id,
        "since": created_from.isoformat() if created_from else None,
        "until": created_to.isoformat() if created_to else None,
        "limit": limit,
        "cursor": cursor,
    }
    return await service.list_runs(db, actor=actor, request_id=_request_id(request), params=params)


@router.get("/runs/{job_id}", response_model=AgentRunTree)
async def get_run(
    request: Request,
    job_id: UUID,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentRunTree:
    return await service.run_tree(db, actor=actor, request_id=_request_id(request), job_id=job_id)


@router.get("/calls/{call_id}", response_model=AgentCallDetail)
async def get_call(
    request: Request,
    call_id: UUID,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentCallDetail:
    return await service.call(db, actor=actor, request_id=_request_id(request), call_id=call_id)


@router.get("/usage", response_model=AgentUsage)
async def get_usage(
    request: Request,
    group_by: GroupBy = "day",
    created_from: datetime | None = From,
    created_to: datetime | None = To,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentUsage:
    params = {
        "group_by": group_by,
        "since": created_from.isoformat() if created_from else None,
        "until": created_to.isoformat() if created_to else None,
    }
    return await service.usage(db, actor=actor, request_id=_request_id(request), params=params)


@router.get("/failures", response_model=AgentFailurePage)
async def list_failures(
    request: Request,
    status: CallStatus | None = None,
    provider: str | None = Query(default=None, max_length=40),
    created_from: datetime | None = From,
    created_to: datetime | None = To,
    limit: int = Limit,
    cursor: str | None = Cursor,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentFailurePage:
    params = {
        "status": status,
        "provider": provider,
        "since": created_from.isoformat() if created_from else None,
        "until": created_to.isoformat() if created_to else None,
        "limit": limit,
        "cursor": cursor,
    }
    return await service.failures(db, actor=actor, request_id=_request_id(request), params=params)


@router.get("/users/{user_id}", response_model=AgentUserUsage)
async def get_user(
    request: Request,
    user_id: UUID,
    created_from: datetime | None = From,
    created_to: datetime | None = To,
    limit: int = Limit,
    cursor: str | None = Cursor,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentUserUsage:
    params = {
        "since": created_from.isoformat() if created_from else None,
        "until": created_to.isoformat() if created_to else None,
        "limit": limit,
        "cursor": cursor,
    }
    return await service.user_usage(
        db, actor=actor, request_id=_request_id(request), user_id=user_id, params=params
    )


@router.get("/people", response_model=AgentPeoplePage)
async def list_people(
    request: Request,
    person: str | None = Query(default=None, max_length=200),
    limit: int = Limit,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentPeoplePage:
    params = {"person": person.strip() if person and person.strip() else None, "limit": limit}
    return await service.people(db, actor=actor, request_id=_request_id(request), params=params)


@router.get("/users/{user_id}/goals", response_model=AgentPersonGoals)
async def list_goals(
    request: Request,
    user_id: UUID,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentPersonGoals:
    return await service.goals(db, actor=actor, request_id=_request_id(request), user_id=user_id)


@router.get("/threads", response_model=AgentThreadList)
async def list_threads(
    request: Request,
    user_id: UUID,
    goal_id: UUID | None = None,
    no_goal: bool = False,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentThreadList:
    params = {"goal_id": str(goal_id) if goal_id else None, "no_goal": "true" if no_goal else None}
    return await service.threads(
        db, actor=actor, request_id=_request_id(request), user_id=user_id, params=params
    )


@router.get("/threads/{thread_id}", response_model=AgentThreadDetail)
async def get_thread(
    request: Request,
    user_id: UUID,
    thread_id: str = ThreadKey,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentThreadDetail:
    return await service.thread(
        db, actor=actor, request_id=_request_id(request), user_id=user_id, thread_id=thread_id
    )


@router.get("/evals/runs", response_model=AgentEvalRunPage)
async def list_eval_runs(
    request: Request,
    kind: str | None = Query(default=None, max_length=60),
    limit: int = Limit,
    cursor: str | None = Cursor,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentEvalRunPage:
    params = {"kind": kind, "limit": limit, "cursor": cursor}
    return await service.eval_runs(db, actor=actor, request_id=_request_id(request), params=params)


@router.get("/evals/runs/{run_id}", response_model=AgentEvalRunDetail)
async def get_eval_run(
    request: Request,
    run_id: UUID,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentEvalRunDetail:
    return await service.eval_run(db, actor=actor, request_id=_request_id(request), run_id=run_id)


@router.get("/evals/compare", response_model=AgentEvalComparison)
async def compare_eval_runs(
    request: Request,
    base: UUID,
    target: UUID,
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentEvalComparison:
    return await service.eval_compare(
        db, actor=actor, request_id=_request_id(request), base=base, target=target
    )


@router.get("/evals/trend", response_model=AgentEvalTrend)
async def eval_trend(
    request: Request,
    kind: str | None = Query(default=None, max_length=60),
    days: int = Query(default=90, ge=1, le=365),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> AgentEvalTrend:
    params = {"kind": kind, "days": days}
    return await service.eval_trend(db, actor=actor, request_id=_request_id(request), params=params)


@router.get(
    "/evals/report",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}, "description": "The report as a PDF"}},
)
async def download_eval_report(
    request: Request,
    run: list[UUID] = Query(default=[], max_length=service.MAX_REPORT_RUNS),
    actor: AdminActor = Depends(_read),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The chosen runs as a PDF; with none chosen, the newest run of every judge model."""
    made, name = await service.eval_report(
        db, actor=actor, request_id=_request_id(request), run_ids=run
    )
    return Response(
        made,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/evals/judge", response_model=AgentJudgeSetup)
async def get_judge_setup(_actor: AdminActor = Depends(_read)) -> AgentJudgeSetup:
    return await service.judge_setup()


@router.post("/evals/judge/models", response_model=AgentJudgeModels)
async def list_judge_models(
    request: Request,
    body: AgentJudgeModelsRequest,
    actor: AdminActor = Depends(_run_evals),
    _limit: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AgentJudgeModels:
    return await service.judge_models(db, actor=actor, request_id=_request_id(request), body=body)


@router.post("/evals/judge", response_model=AgentJudgeStarted, status_code=202)
async def start_judge(
    request: Request,
    body: AgentJudgeStart,
    actor: AdminActor = Depends(_run_evals),
    _limit: AdminActor = Depends(require_admin_write),
    db: AsyncSession = Depends(get_db),
) -> AgentJudgeStarted:
    return await service.start_judge(db, actor=actor, request_id=_request_id(request), body=body)


@router.get("/evals/judge/batches/{batch_id}", response_model=AgentJudgeBatch)
async def get_judge_batch(batch_id: UUID, _actor: AdminActor = Depends(_read)) -> AgentJudgeBatch:
    return await service.judge_batch(batch_id)
