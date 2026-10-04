"""HTTP layer for the companies endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.llm.base import BaseLLMProvider
from app.core.llm.provider import get_llm_provider
from app.db.session import async_session_factory, get_db
from app.schemas.company import (
    CompanyDetail,
    CompanyListResponse,
    CompanyOut,
    CompanySort,
    CompanySource,
    CompanyStage,
    CompanyUpdate,
    OverviewActions,
    OverviewStats,
    PrimaryContactUpdate,
    StageUpdate,
)
from app.schemas.pipeline import MatchRunResult, PipelineRunOut
from app.services import companies as companies_service
from app.services import matching as matching_service
from app.services import overview as overview_service
from app.services import people_records as people_records_service
from app.services import profile as profile_service
from app.services.connectors import enrichment as enrichment_service
from app.services.research import run_research
from app.utils.domain import is_valid_domain, normalize_domain

router = APIRouter(prefix="/api/companies", tags=["companies"])
logger = logging.getLogger(__name__)
_stream_research_tasks: set[asyncio.Task[None]] = set()


@router.get("", response_model=CompanyListResponse)
async def list_companies(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    search: str | None = Query(
        default=None, max_length=253, description="Substring match on domain"
    ),
    stage: CompanyStage | None = Query(default=None),
    sort: CompanySort = Query(default=CompanySort.updated_desc),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    updated_before: datetime | None = Query(default=None),
    source: CompanySource | None = Query(default=None),
    has_contact: bool | None = Query(default=None),
    contacted_after: datetime | None = Query(default=None),
    contacted_only: bool | None = Query(default=None),
) -> CompanyListResponse:
    return await companies_service.list_companies(
        db,
        user_id=user_id,
        search=search,
        stage=stage.value if stage else None,
        sort=sort,
        page=page,
        page_size=page_size,
        updated_before=updated_before,
        source=source.value if source else None,
        has_contact=has_contact,
        contacted_after=contacted_after,
        contacted_only=contacted_only,
    )


@router.get("/overview", response_model=OverviewStats)
async def get_overview(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    contacted_window_days: int = Query(default=14, ge=1, le=365),
) -> OverviewStats:
    return await companies_service.get_overview_stats(
        db, user_id=user_id, contacted_window_days=contacted_window_days
    )


@router.get("/overview/actions", response_model=OverviewActions)
async def get_overview_actions(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> OverviewActions:
    return await overview_service.get_actions(db, user_id=user_id)


@router.post("/research", response_model=CompanyOut, status_code=201)
async def research_domain(
    domain: str = Query(
        ...,
        min_length=3,
        max_length=253,
        description="Company domain, e.g. stripe.com. URLs are accepted and normalized.",
        examples=["stripe.com"],
    ),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    provider: BaseLLMProvider = Depends(get_llm_provider),
) -> CompanyOut:
    """Researches the domain and saves it in one call - there is no preview
    step, entering a domain is what puts it in the caller's companies list."""
    normalized = normalize_domain(domain)
    if not is_valid_domain(normalized):
        raise HTTPException(status_code=422, detail=f"Not a usable domain: {domain!r}")
    enrichment_credentials = await enrichment_service.resolve_credentials(db, user_id=user_id)
    dossier = await run_research(
        normalized,
        user_id=user_id,
        provider=provider,
        enrichment_credentials=enrichment_credentials,
    )
    company = await companies_service.save_research_result(db, user_id=user_id, dossier=dossier)
    return CompanyOut.model_validate(company)


@router.post("/research/stream")
async def stream_research_domain(
    domain: str = Query(..., min_length=3, max_length=253),
    user_id: UUID = Depends(require_user_id),
    provider: BaseLLMProvider = Depends(get_llm_provider),
) -> StreamingResponse:
    """Emit actual research phase/source transitions, then the saved company ID.

    The worker owns its DB session so research can finish and save even if the
    browser closes the progress stream while navigating to another page.
    """
    normalized = normalize_domain(domain)
    if not is_valid_domain(normalized):
        raise HTTPException(status_code=422, detail=f"Not a usable domain: {domain!r}")

    async def events() -> AsyncIterator[str]:
        queue: asyncio.Queue[dict[str, str] | None] = asyncio.Queue()

        async def work() -> None:
            try:
                async with async_session_factory() as db:
                    credentials = await enrichment_service.resolve_credentials(db, user_id=user_id)
                    dossier = await run_research(
                        normalized,
                        user_id=user_id,
                        provider=provider,
                        enrichment_credentials=credentials,
                        on_progress=queue.put_nowait,
                    )
                    queue.put_nowait({"type": "phase", "phase": "saving"})
                    company = await companies_service.save_research_result(
                        db, user_id=user_id, dossier=dossier
                    )
                queue.put_nowait({"type": "complete", "company_id": str(company.id)})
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


@router.post("/match", response_model=PipelineRunOut, status_code=201)
async def start_match(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PipelineRunOut:
    """No domain: this searches for companies matching the caller's own
    profile instead. Pre-checks a profile exists so a caller who hasn't
    finished onboarding gets a clear 404 instead of a job that will just
    fail once picked up."""
    await profile_service.get_profile(db, user_id=user_id)
    run = await matching_service.start_match_run(db, user_id=user_id)
    return PipelineRunOut.model_validate(run)


@router.get("/match/{run_id}", response_model=MatchRunResult)
async def get_match(
    run_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MatchRunResult:
    return await matching_service.get_match_run(db, user_id=user_id, run_id=run_id)


@router.get("/{company_id}", response_model=CompanyDetail)
async def get_company(
    company_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyDetail:
    return await companies_service.get_company_detail(db, user_id=user_id, company_id=company_id)


@router.patch("/{company_id}/stage", response_model=CompanyOut)
async def update_company_stage(
    company_id: UUID,
    body: StageUpdate,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    company = await companies_service.update_stage(
        db, user_id=user_id, company_id=company_id, new_stage=body.stage
    )
    return CompanyOut.model_validate(company)


@router.patch("/{company_id}/primary-contact", response_model=CompanyOut)
async def update_primary_contact(
    company_id: UUID,
    body: PrimaryContactUpdate,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    company = await people_records_service.set_primary_contact(
        db, user_id=user_id, company_id=company_id, person_id=body.person_id
    )
    return CompanyOut.model_validate(company)


@router.patch("/{company_id}", response_model=CompanyOut)
async def update_company(
    company_id: UUID,
    body: CompanyUpdate,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> CompanyOut:
    company = await companies_service.update_notes(
        db, user_id=user_id, company_id=company_id, notes=body.notes
    )
    return CompanyOut.model_validate(company)
