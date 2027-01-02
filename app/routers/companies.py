"""HTTP layer for the companies endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import AwareDatetime
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel.guards import require_research_allowed
from app.billing import credits
from app.core.arq_pool import get_arq_pool
from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.llm.base import BaseLLMProvider
from app.core.llm.provider import get_llm_provider
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import (
    CONTACT_SEARCH_PER_USER,
    JOB_PEOPLE_PER_USER,
    RESEARCH_PER_USER,
)
from app.core.settings import settings
from app.db import companies as companies_db
from app.db.session import async_session_factory, get_db
from app.journeys.job_seeker.scope import current_goal_id
from app.schemas.company import (
    CompanyDetail,
    CompanyListResponse,
    CompanyOut,
    CompanySort,
    CompanyStage,
    CompanyUpdate,
    OverviewInsights,
    OverviewStats,
    PrimaryContactUpdate,
    ResearchBatchIn,
    ResearchBatchOut,
    ResearchStatus,
    StageUpdate,
)
from app.schemas.funded import RecentlyFundedOut
from app.schemas.job_match import Workplace
from app.schemas.job_people import JobPeopleRun
from app.schemas.match_rating import RatingIn, RatingOut
from app.services import companies as companies_service
from app.services import contacts as contacts_service
from app.services import funded_companies as funded_companies_service
from app.services import job_people as job_people_service
from app.services import match_ratings as match_ratings_service
from app.services import overview_insights as overview_insights_service
from app.services import people_records as people_records_service
from app.services import research_jobs
from app.services.connectors import enrichment as enrichment_service
from app.services.research import run_research
from app.services.sourcing_research import research_via_sourcing
from app.utils.domain import is_valid_domain, normalize_domain

router = APIRouter(prefix="/companies", tags=["companies"])
# Set on a stream the browser may re-open: the worker owns the research and
# the stream only replays it. A legacy stream is never resumable (re-opening
# would start a second, possibly billable, run).
RESUMABLE_HEADER = "X-Inroad-Research-Resumable"
logger = logging.getLogger(__name__)
_stream_research_tasks: set[asyncio.Task[None]] = set()


def get_research_llm_provider() -> BaseLLMProvider | None:
    """Sourcing-backed research makes no model call here, and building a
    provider without its key would fail the request before research starts."""
    if settings.research_backend == "sourcing":
        return None
    return get_llm_provider()


@router.get("", response_model=CompanyListResponse)
async def list_companies(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    search: str | None = Query(
        default=None, max_length=253, description="Part of a job title, company, website or place"
    ),
    stage: CompanyStage | None = Query(default=None),
    workplace: Workplace | None = Query(default=None),
    posted_within_days: int | None = Query(default=None, ge=1, le=365),
    saved_before: AwareDatetime | None = Query(
        default=None, description="Only companies already saved by then, such as before a search"
    ),
    sort: CompanySort = Query(default=CompanySort.updated_desc),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> CompanyListResponse:
    return await companies_service.list_companies(
        db,
        user_id=user_id,
        search=search,
        stage=stage.value if stage else None,
        sort=sort,
        page=page,
        page_size=page_size,
        goal_id=goal_id,
        workplace=workplace,
        posted_within_days=posted_within_days,
        saved_before=saved_before,
    )


@router.get("/insights", response_model=OverviewInsights)
async def overview_insights(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> OverviewInsights:
    """The Overview's view of the caller's companies: next steps, roles that
    fit, hiring momentum and skills in demand."""
    return await overview_insights_service.overview(db, user_id=user_id, goal_id=goal_id)


@router.get("/recently-funded", response_model=RecentlyFundedOut)
async def recently_funded(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> RecentlyFundedOut:
    """Companies that raised money in the last year and have an open role
    that fits the caller, newest money first."""
    return await funded_companies_service.recently_funded(db, user_id=user_id, goal_id=goal_id)


@router.get("/overview", response_model=OverviewStats)
async def get_overview(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    contacted_window_days: int = Query(default=14, ge=1, le=365),
) -> OverviewStats:
    return await companies_service.get_overview_stats(
        db, user_id=user_id, contacted_window_days=contacted_window_days, goal_id=goal_id
    )


@router.post(
    "/research",
    response_model=CompanyOut,
    status_code=201,
    dependencies=[
        Depends(limit_by_user(RESEARCH_PER_USER)),
        Depends(require_research_allowed),
    ],
)
async def research_domain(
    domain: str = Query(
        ...,
        min_length=3,
        max_length=253,
        description="Company domain, e.g. stripe.com. URLs are accepted and normalized.",
        examples=["stripe.com"],
    ),
    refresh: bool = Query(
        default=False, description="Research again even if fresh shared research exists."
    ),
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    provider: BaseLLMProvider | None = Depends(get_research_llm_provider),
) -> CompanyOut:
    """Researches the domain and saves it in one call - there is no preview
    step, entering a domain is what puts it in the caller's companies list."""
    normalized = normalize_domain(domain)
    if not is_valid_domain(normalized):
        raise HTTPException(status_code=422, detail=f"Not a usable domain: {domain!r}")
    async with credits.paid(user_id, "company_research"):
        if settings.research_backend == "sourcing":
            dossier = await research_via_sourcing(normalized, refresh=refresh)
        else:
            dossier = await run_research(
                normalized,
                use_cache=not refresh,
                user_id=user_id,
                provider=provider,
                enrichment_credentials=await enrichment_service.resolve_credentials(
                    db, user_id=user_id
                ),
            )
        company = await companies_service.save_research_result(
            db, user_id=user_id, dossier=dossier, goal_id=goal_id
        )
    return CompanyOut.model_validate(company)


@router.post(
    "/research-batch",
    response_model=ResearchBatchOut,
    dependencies=[
        Depends(limit_by_user(RESEARCH_PER_USER)),
        Depends(require_research_allowed),
    ],
)
async def research_batch(
    body: ResearchBatchIn,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ResearchBatchOut:
    """Starts research for companies already in the caller's list, one job each.

    Only saved domains are accepted, so this cannot spend research on
    arbitrary domains. Others come back in skipped."""
    if not (settings.research_backend == "sourcing" and settings.research_orchestration == "job"):
        raise HTTPException(status_code=409, detail="Batch research needs the sourcing job backend")
    saved = await companies_db.list_domains(db, user_id=user_id, goal_id=goal_id)
    started = 0
    skipped: list[str] = []
    seen: set[str] = set()
    for raw in body.domains:
        domain = normalize_domain(raw)
        if domain in seen:
            continue
        seen.add(domain)
        if domain not in saved:
            skipped.append(raw)
            continue
        await research_jobs.start(get_arq_pool(), user_id=user_id, goal_id=goal_id, domain=domain)
        started += 1
    return ResearchBatchOut(started=started, skipped=skipped)


@router.get("/research/status", response_model=ResearchStatus)
async def research_status(
    domain: str = Query(..., min_length=3, max_length=253),
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
) -> ResearchStatus:
    """The caller's latest research of the domain, readable from any API
    process: what a reconnecting browser checks before re-attaching."""
    normalized = normalize_domain(domain)
    state = await research_jobs.status(
        get_arq_pool(), user_id=user_id, goal_id=goal_id, domain=normalized
    )
    if state is None:
        raise HTTPException(status_code=404, detail="No recent research for this domain")
    return ResearchStatus(domain=normalized, **state)


@router.post(
    "/research/stream",
    dependencies=[
        Depends(limit_by_user(RESEARCH_PER_USER)),
        Depends(require_research_allowed),
    ],
)
async def stream_research_domain(
    domain: str = Query(..., min_length=3, max_length=253),
    refresh: bool = Query(default=False),
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    provider: BaseLLMProvider | None = Depends(get_research_llm_provider),
) -> StreamingResponse:
    """Emit actual research phase/source transitions, then the saved company ID.

    On the sourcing backend the API worker does the research and the save
    (research_jobs); this stream replays its progress, so calling it again
    for the same domain re-attaches instead of starting over.
    """
    normalized = normalize_domain(domain)
    if not is_valid_domain(normalized):
        raise HTTPException(status_code=422, detail=f"Not a usable domain: {domain!r}")
    if settings.research_backend == "sourcing" and settings.research_orchestration == "job":
        return _sse(
            _job_events(normalized, user_id=user_id, goal_id=goal_id, refresh=refresh),
            {RESUMABLE_HEADER: "1"},
        )

    async def events() -> AsyncIterator[str]:
        queue: asyncio.Queue[dict[str, str] | None] = asyncio.Queue()

        async def work() -> None:
            try:
                async with (
                    credits.paid(user_id, "company_research"),
                    async_session_factory() as db,
                ):
                    if settings.research_backend == "sourcing":
                        # Sourcing's people are shared public data; the
                        # caller's own Apollo/Hunter lookup runs on save.
                        dossier = await research_via_sourcing(
                            normalized, on_progress=queue.put_nowait, refresh=refresh
                        )
                    else:
                        dossier = await run_research(
                            normalized,
                            use_cache=not refresh,
                            user_id=user_id,
                            provider=provider,
                            enrichment_credentials=await enrichment_service.resolve_credentials(
                                db, user_id=user_id
                            ),
                            on_progress=queue.put_nowait,
                        )
                    queue.put_nowait({"type": "phase", "phase": "saving"})
                    company = await companies_service.save_research_result(
                        db, user_id=user_id, dossier=dossier, goal_id=goal_id
                    )
                queue.put_nowait({"type": "complete", "company_id": str(company.id)})
            except AppError as exc:
                queue.put_nowait(_refusal(exc))
            except Exception:  # noqa: BLE001 - send a terminal event after a streaming response starts
                logger.exception("streamed research failed for %s", normalized)
                queue.put_nowait({"type": "error", "message": "Research could not complete."})
            finally:
                queue.put_nowait(None)

        # The task keeps running if the browser disconnects; its session is
        # independent of the response and it still commits the research result.
        task = asyncio.create_task(work())
        _stream_research_tasks.add(task)
        task.add_done_callback(_stream_research_tasks.discard)
        yield f"data: {json.dumps({'type': 'phase', 'phase': 'verified'})}\n\n"
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=10)
            except TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if event is None:
                break
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


def _refusal(exc: AppError) -> dict[str, str]:
    return {"type": "error", "message": exc.message, "code": exc.code}


async def _job_events(
    domain: str, *, user_id: UUID, goal_id: UUID, refresh: bool
) -> AsyncIterator[str]:
    yield f"data: {json.dumps({'type': 'phase', 'phase': 'verified'})}\n\n"
    redis = get_arq_pool()
    try:
        ticket = await research_jobs.start(
            redis, user_id=user_id, goal_id=goal_id, domain=domain, refresh=refresh
        )
        async for event in research_jobs.follow(redis, ticket):
            yield ": keep-alive\n\n" if event is None else f"data: {json.dumps(event)}\n\n"
    except AppError as exc:
        yield f"data: {json.dumps(_refusal(exc))}\n\n"
    except Exception:  # noqa: BLE001 - the response has started; end it with a terminal event
        logger.exception("research job stream failed for %s", domain)
        failed = {"type": "error", "message": "Research could not complete."}
        yield f"data: {json.dumps(failed)}\n\n"


def _sse(events: AsyncIterator[str], extra: dict[str, str] | None = None) -> StreamingResponse:
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            **(extra or {}),
        },
    )


@router.get("/{company_id}", response_model=CompanyDetail)
async def get_company(
    company_id: UUID,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyDetail:
    return await companies_service.get_company_detail(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )


@router.patch("/{company_id}/stage", response_model=CompanyOut)
async def update_company_stage(
    company_id: UUID,
    body: StageUpdate,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    company = await companies_service.update_stage(
        db, user_id=user_id, company_id=company_id, new_stage=body.stage, goal_id=goal_id
    )
    return CompanyOut.model_validate(company)


@router.patch("/{company_id}/primary-contact", response_model=CompanyOut)
async def update_primary_contact(
    company_id: UUID,
    body: PrimaryContactUpdate,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    company = await people_records_service.set_primary_contact(
        db, user_id=user_id, company_id=company_id, person_id=body.person_id, goal_id=goal_id
    )
    return CompanyOut.model_validate(company)


@router.post(
    "/{company_id}/contacts/search",
    response_model=CompanyDetail,
    dependencies=[Depends(limit_by_user(CONTACT_SEARCH_PER_USER))],
)
async def search_more_contacts(
    company_id: UUID,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyDetail:
    """One Hunter domain search with the caller's own key, then who to
    contact is chosen again. Spends the caller's Hunter credits."""
    await contacts_service.find_more_contacts(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    return await companies_service.get_company_detail(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )


@router.post(
    "/{company_id}/people/search",
    response_model=JobPeopleRun,
    status_code=201,
    dependencies=[Depends(limit_by_user(JOB_PEOPLE_PER_USER))],
)
async def search_job_people(
    company_id: UUID,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> JobPeopleRun:
    """Looks for someone to write to about this job on public pages. No key of the
    caller's is used. Pressed twice, it is the same search."""
    return await job_people_service.start(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )


@router.get("/{company_id}/people/search", response_model=JobPeopleRun | None)
async def get_job_people_search(
    company_id: UUID,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> JobPeopleRun | None:
    """The latest such search for this company; null when there was none."""
    return await job_people_service.latest(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )


@router.put("/{company_id}/ratings", response_model=RatingOut)
async def rate_match(
    company_id: UUID,
    body: RatingIn,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> RatingOut:
    """Good fit or not for me, on the company (no role_key) or one of its
    fitting roles. Rating it again replaces the earlier verdict."""
    return await match_ratings_service.rate(
        db, user_id=user_id, company_id=company_id, body=body, goal_id=goal_id
    )


@router.delete("/{company_id}/ratings", status_code=204)
async def withdraw_rating(
    company_id: UUID,
    role_key: str = Query(default="", max_length=64),
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await match_ratings_service.withdraw(
        db, user_id=user_id, company_id=company_id, role_key=role_key, goal_id=goal_id
    )


@router.patch("/{company_id}", response_model=CompanyOut)
async def update_company(
    company_id: UUID,
    body: CompanyUpdate,
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    company = await companies_service.update_notes(
        db, user_id=user_id, company_id=company_id, notes=body.notes, goal_id=goal_id
    )
    return CompanyOut.model_validate(company)
