"""Reads agent observability from inroad-agents and records each view in the
admin audit trail. The one thing it starts there is an evaluation."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any, TypeVar
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_agent_observability import report
from app.admin_agent_observability.names import add_names, matches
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
from app.core.admin_audit import AdminAuditAction, AdminAuditOutcome
from app.core.admin_auth import AdminActor
from app.core.errors import AppError
from app.core.settings import settings
from app.db.admin import audit_events
from app.services.admin.service_client import AdminPeerClient, AdminPeerError

_SCOPE = "observability:read"
_EVALUATE = "observability:evaluate"
# The agents service reads each page from LangSmith, which takes longer than a database.
_TIMEOUT_SECONDS = 35
# Everyone in the record: a search by name can only be done here, where the names are.
_ALL_PEOPLE = 5000
_JUDGE_KIND = "ask_judge"
# The most runs in one report, and how many are read at once.
MAX_REPORT_RUNS = 8
_READS_AT_ONCE = 4
_Model = TypeVar("_Model", bound=BaseModel)

# What inroad-agents answers about an evaluation, in words for the person who asked for it.
_EVALUATION_ERRORS = {
    "evaluation_running": (409, "An evaluation is already running. Wait for it to finish."),
    "evaluation_off": (409, "Evaluations cannot be run in this environment."),
    "judge_key_missing": (422, "No API key is saved for this provider. Enter one."),
    "judge_key_rejected": (422, "The provider did not accept this API key."),
    "judge_key_leaked": (
        422,
        "The provider turned this API key off because it was found in public. Create a new key.",
    ),
    "judge_project_denied": (
        422,
        "The provider has blocked the project this API key belongs to. "
        "Use a key from another project, or contact the provider.",
    ),
    "judge_api_disabled": (
        422,
        "The model API is not turned on for this key's project. "
        "Turn it on with the provider, then try again.",
    ),
    "judge_key_restricted": (
        422,
        "This API key is restricted and may not call this model API. "
        "Change its restrictions, or use another key.",
    ),
    "judge_key_not_allowed": (
        422,
        "The provider knows this API key but refuses to run models with it. "
        "Use another key, or leave the box empty to use the saved one.",
    ),
    "judge_no_credit": (422, "This API key has no credit left with its provider."),
    "judge_package_missing": (503, "This provider is not set up on the agents service."),
    "judge_models_unavailable": (502, "The provider did not give its list of models."),
}


def _unavailable(status_code: int = 503) -> AppError:
    return AppError(
        "agents_unavailable", "The agents service is unavailable.", status_code=status_code
    )


async def _get(path: str, params: dict[str, Any] | None = None) -> Any:
    query = {key: value for key, value in (params or {}).items() if value is not None}
    return await _request("GET", path, scope=_SCOPE, params=query or None)


async def _evaluate(path: str, body: dict[str, Any]) -> Any:
    try:
        return await _request("POST", path, scope=_EVALUATE, json_body=body)
    except AppError as exc:
        if exc.code == "invalid_filter":
            raise AppError(
                "invalid_evaluation", "Check the model, the key and the limits", status_code=422
            ) from None
        raise


async def _request(method: str, path: str, **options: Any) -> Any:
    try:
        client = AdminPeerClient(
            base_url=settings.agents_base_url, audience="inroad-agents", timeout=_TIMEOUT_SECONDS
        )
        return await client.request(method, path, **options)
    except AdminPeerError as exc:
        if exc.code in _EVALUATION_ERRORS:
            status_code, message = _EVALUATION_ERRORS[exc.code]
            raise AppError(exc.code, message, status_code=status_code) from None
        if exc.code == "agent_record_off":
            # The agents service is up, but keeps no record in this environment.
            raise AppError(exc.code, "Agent recording is off.", status_code=501) from None
        if exc.status_code == 404:
            raise AppError("agent_run_not_found", "Not found", status_code=404) from None
        if exc.status_code == 422:
            raise AppError("invalid_filter", "Invalid filter or cursor", status_code=422) from None
        if exc.status_code == 504:
            # The agents service is up; LangSmith, where the record is kept, did not answer.
            raise AppError(
                "agent_record_unavailable",
                "The agent record cannot be read right now.",
                status_code=504,
            ) from None
        raise _unavailable(503 if exc.status_code >= 500 else 502) from None


def _parse(model: type[_Model], body: Any) -> _Model:
    try:
        return model.model_validate(body)
    except ValidationError:
        raise _unavailable(502) from None


async def _audit(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    operation: str,
    target_type: str | None = None,
    target_id: str | None = None,
    target_user_id: UUID | None = None,
    action: AdminAuditAction = AdminAuditAction.RUNS_VIEW,
    outcome: AdminAuditOutcome = AdminAuditOutcome.SUCCEEDED,
    details: dict[str, Any] | None = None,
) -> None:
    await audit_events.record(
        db,
        action=action,
        outcome=outcome,
        admin_user_id=actor.user.id,
        target_user_id=target_user_id,
        target_type=target_type,
        target_id=target_id,
        details={"operation": f"agent_runs.{operation}", **(details or {})},
        request_id=request_id,
    )
    await db.commit()


async def list_runs(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, params: dict[str, Any]
) -> AgentRunPage:
    page = _parse(AgentRunPage, await _get("/v1/observability/runs", params))
    await add_names(db, page.items)
    await _audit(db, actor=actor, request_id=request_id, operation="list_runs")
    return page


async def run_tree(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, job_id: UUID
) -> AgentRunTree:
    tree = _parse(AgentRunTree, await _get(f"/v1/observability/runs/{job_id}"))
    await add_names(db, [tree.run])
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="view_run",
        target_type="agent_run",
        target_id=str(job_id),
        target_user_id=tree.run.user_id,
    )
    return tree


async def call(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, call_id: UUID
) -> AgentCallDetail:
    detail = _parse(AgentCallDetail, await _get(f"/v1/observability/calls/{call_id}"))
    await add_names(db, [detail])
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="view_call",
        target_type="agent_call",
        target_id=str(call_id),
        target_user_id=detail.user_id,
    )
    return detail


async def usage(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, params: dict[str, Any]
) -> AgentUsage:
    result = _parse(AgentUsage, await _get("/v1/observability/usage", params))
    await _audit(db, actor=actor, request_id=request_id, operation="usage")
    return result


async def failures(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, params: dict[str, Any]
) -> AgentFailurePage:
    page = _parse(AgentFailurePage, await _get("/v1/observability/failures", params))
    await add_names(db, page.items)
    await _audit(db, actor=actor, request_id=request_id, operation="list_failures")
    return page


async def user_usage(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    user_id: UUID,
    params: dict[str, Any],
) -> AgentUserUsage:
    result = _parse(AgentUserUsage, await _get(f"/v1/observability/users/{user_id}", params))
    await add_names(db, [result, *result.runs.items])
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="view_user",
        target_type="user",
        target_id=str(user_id),
        target_user_id=user_id,
    )
    return result


async def people(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, params: dict[str, Any]
) -> AgentPeoplePage:
    person, limit = params.get("person"), params["limit"]
    query = {"limit": _ALL_PEOPLE if person else limit}
    page = _parse(AgentPeoplePage, await _get("/v1/observability/people", query))
    await add_names(db, page.items)
    if person:
        page.items = [p for p in page.items if matches(p, person)][:limit]
    await _audit(db, actor=actor, request_id=request_id, operation="list_people")
    return page


async def goals(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, user_id: UUID
) -> AgentPersonGoals:
    result = _parse(AgentPersonGoals, await _get(f"/v1/observability/users/{user_id}/goals"))
    await add_names(db, [result])
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="list_goals",
        target_type="user",
        target_id=str(user_id),
        target_user_id=user_id,
    )
    return result


async def threads(
    db: AsyncSession,
    *,
    actor: AdminActor,
    request_id: str | None,
    user_id: UUID,
    params: dict[str, Any],
) -> AgentThreadList:
    query = {**params, "user_id": str(user_id)}
    result = _parse(AgentThreadList, await _get("/v1/observability/threads", query))
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="list_threads",
        target_type="user",
        target_id=str(user_id),
        target_user_id=user_id,
    )
    return result


async def thread(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, user_id: UUID, thread_id: str
) -> AgentThreadDetail:
    path = f"/v1/observability/threads/{quote(thread_id, safe=':')}"
    detail = _parse(AgentThreadDetail, await _get(path, {"user_id": str(user_id)}))
    await add_names(db, [detail])
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="view_thread",
        target_type="agent_thread",
        target_id=thread_id,
        target_user_id=user_id,
    )
    return detail


async def eval_runs(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, params: dict[str, Any]
) -> AgentEvalRunPage:
    page = _parse(AgentEvalRunPage, await _get("/v1/observability/evals/runs", params))
    await _audit(db, actor=actor, request_id=request_id, operation="list_eval_runs")
    return page


async def eval_run(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, run_id: UUID
) -> AgentEvalRunDetail:
    detail = _parse(AgentEvalRunDetail, await _get(f"/v1/observability/evals/runs/{run_id}"))
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="view_eval_run",
        target_type="eval_run",
        target_id=str(run_id),
    )
    return detail


async def eval_compare(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, base: UUID, target: UUID
) -> AgentEvalComparison:
    params = {"base": str(base), "target": str(target)}
    result = _parse(AgentEvalComparison, await _get("/v1/observability/evals/compare", params))
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="compare_eval_runs",
        target_type="eval_run",
        target_id=str(target),
    )
    return result


async def eval_trend(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, params: dict[str, Any]
) -> AgentEvalTrend:
    result = _parse(AgentEvalTrend, await _get("/v1/observability/evals/trend", params))
    await _audit(db, actor=actor, request_id=request_id, operation="eval_trend")
    return result


async def eval_report(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, run_ids: list[UUID]
) -> tuple[bytes, str]:
    """(the PDF, its file name) for these runs, or for the newest run of every judge model."""
    now = datetime.now(UTC)
    ids = list(dict.fromkeys(run_ids)) or await _newest_of_each_judge()
    if not ids:
        raise AppError(
            "no_evaluation_yet", "There is no finished evaluation to report yet.", status_code=404
        )
    gate = asyncio.Semaphore(_READS_AT_ONCE)

    async def read(run_id: UUID) -> AgentEvalRunDetail:
        async with gate:
            return _parse(AgentEvalRunDetail, await _get(f"/v1/observability/evals/runs/{run_id}"))

    details = list(await asyncio.gather(*map(read, ids)))
    made = await asyncio.to_thread(report.make, details, made_at=now)
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="download_eval_report",
        target_type="eval_run",
        target_id=str(ids[0]) if len(ids) == 1 else None,
        details={"runs": [str(run_id) for run_id in ids]},
    )
    return made, f"introlee-evaluation-{now:%Y-%m-%d}.pdf"


async def _newest_of_each_judge() -> list[UUID]:
    params = {"kind": _JUDGE_KIND, "limit": 100}
    page = _parse(AgentEvalRunPage, await _get("/v1/observability/evals/runs", params))
    newest: dict[tuple[str | None, str | None], UUID] = {}
    for run in page.items:  # newest first
        newest.setdefault((run.judge_provider, run.judge_model), run.id)
    return list(newest.values())[:MAX_REPORT_RUNS]


# The setup and the progress of a batch hold no one's data, and a page asks for the progress
# every few seconds, so neither is audited. Starting one is, and so is reading its results.


async def judge_setup() -> AgentJudgeSetup:
    return _parse(AgentJudgeSetup, await _get("/v1/observability/evals/judge"))


async def judge_batch(batch_id: UUID) -> AgentJudgeBatch:
    path = f"/v1/observability/evals/judge/batches/{batch_id}"
    return _parse(AgentJudgeBatch, await _get(path))


async def judge_models(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, body: AgentJudgeModelsRequest
) -> AgentJudgeModels:
    found = _parse(
        AgentJudgeModels,
        await _evaluate("/v1/observability/evals/judge/models", body.for_agents()),
    )
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="list_judge_models",
        action=AdminAuditAction.EVALS_RUN,
        details={"provider": body.provider, "typed_key": body.api_key is not None},
    )
    return found


async def start_judge(
    db: AsyncSession, *, actor: AdminActor, request_id: str | None, body: AgentJudgeStart
) -> AgentJudgeStarted:
    # What was asked for, for the audit trail: whether a key was typed, never the key.
    asked = {
        "judges": [
            {"provider": j.provider, "model": j.model, "typed_key": j.api_key is not None}
            for j in body.judges
        ],
        "limit": body.limit,
        "days": body.days,
    }
    try:
        started = _parse(
            AgentJudgeStarted,
            await _evaluate(
                "/v1/observability/evals/judge",
                {
                    "judges": [judge.for_agents() for judge in body.judges],
                    "limit": body.limit,
                    "days": body.days,
                },
            ),
        )
    except AppError as exc:
        await _audit(
            db,
            actor=actor,
            request_id=request_id,
            operation="start_evaluation",
            action=AdminAuditAction.EVALS_RUN,
            outcome=AdminAuditOutcome.FAILED,
            details={**asked, "error": exc.code},
        )
        raise
    await _audit(
        db,
        actor=actor,
        request_id=request_id,
        operation="start_evaluation",
        target_type="eval_batch",
        target_id=str(started.batch_id),
        action=AdminAuditAction.EVALS_RUN,
        details=asked,
    )
    return started
