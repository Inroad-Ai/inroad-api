"""Business logic for companies and their research runs. Doesn't know it's
running behind FastAPI: takes plain values (plus a bearer token to forward),
returns Pydantic response models."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from app.core.errors import AppError
from app.db import companies as companies_db
from app.schemas.company import (
    CompanyDetail,
    CompanyOut,
    CompanySort,
    CompanyStage,
    CompanyListResponse,
    OverviewStats,
    ResearchRunSummary,
    WeeklyCompanyCount,
)
from app.schemas.dossier import CompanyDossier

# How many prior research_runs rows to surface on the profile page's history
# list. Not user-configurable: this is a UI display cap, not a query limit
# users have any reason to tune.
RECENT_RESEARCH_RUNS_LIMIT = 5

# How many trailing weeks the Overview "companies added over time" chart
# shows. A UI display cap, not something callers tune.
WEEKLY_TREND_WEEKS = 12


def _parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _week_start(dt: datetime) -> date:
    day = dt.date()
    return day - timedelta(days=day.weekday())


async def list_companies(
    *,
    token: str,
    user_id: str,
    search: Optional[str],
    stage: Optional[str],
    sort: CompanySort,
    page: int,
    page_size: int,
) -> CompanyListResponse:
    rows, total = await companies_db.list_companies(
        token=token,
        user_id=user_id,
        search=search,
        stage=stage,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return CompanyListResponse(
        items=[CompanyOut.model_validate(row) for row in rows],
        page=page,
        page_size=page_size,
        total=total,
    )


def _company_fields_from_dossier(dossier: CompanyDossier) -> dict[str, Any]:
    """Current-state fields a research run overwrites. Deliberately excludes
    stage/contacted_at/notes - those are pipeline state, not research
    output, and re-researching a company must never reset them."""
    homepage = dossier.homepage
    hiring = dossier.hiring
    return {
        "homepage_url": homepage.final_url if homepage else None,
        "homepage_title": homepage.title if homepage else None,
        "homepage_description": homepage.description if homepage else None,
        "is_hiring": hiring.is_hiring if hiring else None,
        "open_roles": hiring.open_roles if hiring else None,
        "hiring_source": hiring.source if hiring else None,
        "careers_url": hiring.careers_url if hiring else None,
        "sample_roles": hiring.sample_roles if hiring else [],
    }


async def save_research_result(
    *, token: str, user_id: str, dossier: CompanyDossier
) -> CompanyOut:
    """Turns "ran a research fetch" into "saved to pipeline": upserts the
    company row on (user_id, domain) and inserts the matching research_runs
    row with the raw dossier. The single place this happens - the explicit
    save endpoint and any future scheduled run both call this, so the two
    never drift apart."""
    company_row = await companies_db.upsert_company(
        token=token,
        user_id=user_id,
        domain=dossier.domain,
        fields=_company_fields_from_dossier(dossier),
    )
    await companies_db.insert_research_run(
        token=token,
        user_id=user_id,
        company_id=company_row["id"],
        raw_response=dossier.model_dump(mode="json"),
        partial=dossier.partial,
        from_cache=dossier.from_cache,
        elapsed_ms=dossier.elapsed_ms,
    )
    return CompanyOut.model_validate(company_row)


async def get_company(*, token: str, user_id: str, company_id: str) -> CompanyDetail:
    company_row = await companies_db.get_company(
        token=token, user_id=user_id, company_id=company_id
    )
    if company_row is None:
        raise AppError("company_not_found", "Company not found", status_code=404)

    runs, run_count = await companies_db.list_research_runs(
        token=token,
        user_id=user_id,
        company_id=company_id,
        limit=RECENT_RESEARCH_RUNS_LIMIT,
    )
    latest_research = CompanyDossier.model_validate(runs[0]["raw_response"]) if runs else None

    return CompanyDetail(
        **CompanyOut.model_validate(company_row).model_dump(),
        latest_research=latest_research,
        research_run_count=run_count,
        recent_research_runs=[ResearchRunSummary.model_validate(run) for run in runs],
    )


def _should_set_contacted_at(current_contacted_at: Optional[Any], new_stage: str) -> bool:
    """contacted_at is set once, on the first transition into 'contacted',
    and never again - later re-entries into 'contacted' (e.g. after moving
    back to 'researched' and forward again) must not overwrite it. The rule
    is only ever "was it already set", not "what was the previous stage": a
    company that skipped straight past 'contacted' once already still keeps
    its original timestamp."""
    return new_stage == CompanyStage.contacted.value and current_contacted_at is None


async def update_stage(
    *, token: str, user_id: str, company_id: str, new_stage: CompanyStage
) -> CompanyOut:
    current = await companies_db.get_company(token=token, user_id=user_id, company_id=company_id)
    if current is None:
        raise AppError("company_not_found", "Company not found", status_code=404)

    fields: dict[str, Any] = {"stage": new_stage.value}
    if _should_set_contacted_at(current.get("contacted_at"), new_stage.value):
        fields["contacted_at"] = datetime.now(timezone.utc).isoformat()

    updated = await companies_db.update_company(
        token=token, user_id=user_id, company_id=company_id, fields=fields
    )
    if updated is None:
        raise AppError("company_not_found", "Company not found", status_code=404)
    return CompanyOut.model_validate(updated)


async def update_company(
    *, token: str, user_id: str, company_id: str, notes: Optional[str]
) -> CompanyOut:
    updated = await companies_db.update_company(
        token=token, user_id=user_id, company_id=company_id, fields={"notes": notes}
    )
    if updated is None:
        raise AppError("company_not_found", "Company not found", status_code=404)
    return CompanyOut.model_validate(updated)


async def get_overview_stats(
    *, token: str, user_id: str, contacted_window_days: int
) -> OverviewStats:
    rows = await companies_db.list_companies_for_overview(token=token, user_id=user_id)

    by_stage: dict[str, int] = {stage.value: 0 for stage in CompanyStage}
    contacted_within_window = 0
    contacted_within_prior_window = 0
    now = datetime.now(timezone.utc)
    window_cutoff = now - timedelta(days=contacted_window_days)
    prior_cutoff = window_cutoff - timedelta(days=contacted_window_days)

    # Zero-filled trailing weeks, oldest first, so the chart has no gaps for
    # weeks with no companies added.
    current_week_start = _week_start(now)
    week_starts = [
        current_week_start - timedelta(weeks=offset)
        for offset in range(WEEKLY_TREND_WEEKS - 1, -1, -1)
    ]
    weekly_counts: dict[date, int] = {week: 0 for week in week_starts}
    earliest_week = week_starts[0]

    for row in rows:
        stage = row.get("stage")
        if stage in by_stage:
            by_stage[stage] += 1

        contacted_at = row.get("contacted_at")
        if contacted_at:
            contacted_dt = _parse_timestamp(contacted_at)
            if contacted_dt >= window_cutoff:
                contacted_within_window += 1
            elif contacted_dt >= prior_cutoff:
                contacted_within_prior_window += 1

        created_at = row.get("created_at")
        if created_at:
            week = _week_start(_parse_timestamp(created_at))
            if week >= earliest_week:
                weekly_counts[week] += 1

    return OverviewStats(
        total_companies=len(rows),
        by_stage=by_stage,
        contacted_within_prior_window=contacted_within_prior_window,
        companies_by_week=[
            WeeklyCompanyCount(week_start=week, count=weekly_counts[week])
            for week in week_starts
        ],
        contacted_window_days=contacted_window_days,
        contacted_within_window=contacted_within_window,
    )
