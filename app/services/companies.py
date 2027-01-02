"""Business logic for companies and their research runs on the app's own
Postgres."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import people as people_db
from app.db import research_run as research_run_db
from app.db import today_item_states as today_item_states_db
from app.models.company import Company
from app.pipelines.state import MatchCandidate
from app.schemas.company import (
    CompanyDetail,
    CompanyListResponse,
    CompanyMatchOut,
    CompanyOut,
    CompanySort,
    CompanyStage,
    FittingRoleOut,
    MatchPartOut,
    OverviewStats,
    ResearchRunSummary,
    RoleMatchOut,
    RoleTeamOut,
    SkillMatchOut,
    WeeklyCompanyCount,
)
from app.schemas.dossier import CompanyDossier
from app.schemas.job_match import Workplace
from app.schemas.people import PersonOut
from app.services import company_backers, company_funding, company_insights, match_rescore
from app.services import contacts as contacts_service
from app.services import match_ratings as match_ratings_service
from app.services import people_status as people_status_service
from app.services.match_score import CompanyScore, MatchScore, band
from app.services.profile import find_snapshot

# Display caps for the profile history list and the Overview trend chart.
# Not query limits callers tune.
RECENT_RESEARCH_RUNS_LIMIT = 5
WEEKLY_TREND_WEEKS = 12

_COMPANY_NOT_FOUND = AppError("company_not_found", "Company not found", status_code=404)


def _week_start(value: datetime) -> date:
    day = value.date()
    return day - timedelta(days=day.weekday())


async def list_companies(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    search: str | None,
    stage: str | None,
    sort: CompanySort,
    page: int,
    page_size: int,
    workplace: Workplace | None = None,
    posted_within_days: int | None = None,
    saved_before: datetime | None = None,
) -> CompanyListResponse:
    rows, total = await companies_db.list_companies(
        db,
        user_id=user_id,
        search=search,
        stage=stage,
        sort=sort,
        page=page,
        page_size=page_size,
        goal_id=goal_id,
        workplace=workplace,
        posted_since=(
            datetime.now(UTC).date() - timedelta(days=posted_within_days)
            if posted_within_days
            else None
        ),
        saved_before=saved_before,
    )
    items = [CompanyOut.model_validate(row) for row in rows]
    return CompanyListResponse(
        items=await company_funding.attach(items),
        page=page,
        page_size=page_size,
        total=total,
    )


async def get_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> Company:
    """404s for a company that doesn't exist and for one belonging to someone
    else, identically: a guessed id must not confirm another user's data."""
    company = await companies_db.get_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    if company is None:
        raise _COMPANY_NOT_FOUND
    return company


async def get_company_detail(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> CompanyDetail:
    """The saved row plus its research trail, for the profile page."""
    company = await get_company(db, user_id=user_id, company_id=company_id, goal_id=goal_id)
    runs, run_count = await research_run_db.list_research_runs(
        db,
        user_id=user_id,
        company_id=company_id,
        limit=RECENT_RESEARCH_RUNS_LIMIT,
        goal_id=goal_id,
    )
    people_rows = await people_db.list_people_for_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    people = [PersonOut.model_validate(row) for row in people_rows]
    primary_contact = next(
        (person for person in people if person.id == company.primary_contact_id), None
    )

    latest = CompanyDossier.model_validate(runs[0].raw_response) if runs else None
    taught = await match_ratings_service.taught(db, user_id=user_id, goal_id=goal_id)
    found = company_insights.insights(
        company, latest, await find_snapshot(db, user_id=user_id), taught.at(company.id)
    )

    saved_role = match_rescore.matched_role(company, found.fitting)

    # Validated straight from the ORM row, not from CompanyOut(...).model_dump():
    # model_dump() keys by field name ("profile"), but that field reads via
    # validation_alias="profile_json", so re-validating that dict through
    # CompanyDetail(**...) silently drops it back to the default (None) - the
    # alias only matches the ORM attribute, not the dumped dict's key.
    detail = CompanyDetail.model_validate(company)
    ratings = await match_ratings_service.for_company(
        db, user_id=user_id, company_id=company.id, goal_id=goal_id
    )
    # Neither reads the database, so they go together.
    [funded], backers = await asyncio.gather(
        company_funding.attach([detail]), company_backers.for_domain(company.domain)
    )
    return detail.model_copy(
        update={
            "funding_round": funded.funding_round,
            "latest_research": latest,
            "research_run_count": run_count,
            "recent_research_runs": [ResearchRunSummary.model_validate(run) for run in runs],
            "people": people,
            "people_status": people_status_service.status_for_company(latest, len(people)),
            "primary_contact": primary_contact,
            "fitting_roles": [
                FittingRoleOut(
                    title=f.title,
                    url=f.url,
                    reason=f.reason,
                    key=f.key,
                    match=role_match(f.match, saved=company.fit_score if f is saved_role else None),
                    posted_at=f.posted_at,
                )
                for f in found.fitting
            ],
            "old_roles": found.old_roles,
            "contact_search_title": found.search_title,
            "match": company_match(found.score) if found.score else None,
            "skill_match": SkillMatchOut(**asdict(found.skill_match))
            if found.skill_match
            else None,
            "role_team": RoleTeamOut(**asdict(found.role_team)) if found.role_team else None,
            "ratings": ratings,
            "backed_by": backers,
        }
    )


def role_match(found: MatchScore, *, saved: int | None = None) -> RoleMatchOut:
    """`saved` is the score the list shows for this very job. The same job read on a
    later day scores a little less for its age, and two numbers for it read as doubt."""
    score = found.score if saved is None else saved
    return RoleMatchOut(
        score=score,
        band=band(score),
        parts=[MatchPartOut(**asdict(part)) for part in found.parts],
        matched_skills=list(found.matched),
        missing_skills=list(found.missing),
    )


def company_match(found: CompanyScore) -> CompanyMatchOut:
    return CompanyMatchOut(
        score=found.score,
        band=found.band,
        parts=[MatchPartOut(**asdict(part)) for part in found.parts],
    )


def _company_fields_from_dossier(dossier: CompanyDossier) -> dict[str, Any]:
    """Excludes stage/contacted_at/notes: re-researching must not reset
    pipeline state."""
    homepage = dossier.homepage
    hiring = dossier.hiring
    # The job board's own name when the site gave no title: better than showing
    # the bare domain. With neither, the name saved with the match stays.
    title = (homepage.title if homepage else None) or (hiring.company_name if hiring else None)
    return {
        **({"homepage_title": title} if title else {}),
        "homepage_url": homepage.final_url if homepage else None,
        "homepage_description": homepage.description if homepage else None,
        "logo_url": homepage.logo_url if homepage else None,
        "is_hiring": hiring.is_hiring if hiring else None,
        "open_roles": hiring.open_roles if hiring else None,
        "hiring_source": hiring.source if hiring else None,
        "careers_url": hiring.careers_url if hiring else None,
        "sample_roles": hiring.sample_roles if hiring else [],
        "profile_json": (dossier.profile.model_dump(mode="json") if dossier.profile else None),
    }


async def save_research_result(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, dossier: CompanyDossier
) -> Company:
    """Upserts the company on (user_id, domain), its found people and who to
    contact, and appends its research_runs row, all in one transaction. One
    of two places a company is created; the other is save_matched_company.
    After the commit, the first pick's email is looked up with the user's
    own Hunter or Apollo key, if they connected one."""
    company = await companies_db.upsert_company(
        db,
        user_id=user_id,
        domain=dossier.domain,
        values=_company_fields_from_dossier(dossier),
        goal_id=goal_id,
    )
    if dossier.people is not None:
        await people_db.upsert_people(
            db,
            user_id=user_id,
            company_id=company.id,
            people=dossier.people.people,
            goal_id=goal_id,
        )
    await contacts_service.choose_contacts(
        db, user_id=user_id, company=company, dossier=dossier, goal_id=goal_id
    )
    await match_rescore.rescore_one(
        db, user_id=user_id, goal_id=goal_id, company=company, dossier=dossier
    )
    await research_run_db.insert_research_run(
        db,
        user_id=user_id,
        company_id=company.id,
        raw_response=dossier.model_dump(mode="json"),
        partial=dossier.partial,
        from_cache=dossier.from_cache,
        elapsed_ms=dossier.elapsed_ms,
        goal_id=goal_id,
    )
    await db.commit()
    await contacts_service.enrich_first_pick(
        db, user_id=user_id, company_id=company.id, goal_id=goal_id
    )
    return company


def _should_set_contacted_at(current_contacted_at: datetime | None, new_stage: str) -> bool:
    """Set once and never overwritten, so re-entering 'contacted' later keeps
    the original timestamp. The test is "was it already set", never "what was
    the previous stage"."""
    return new_stage == CompanyStage.contacted.value and current_contacted_at is None


async def update_stage(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, new_stage: CompanyStage
) -> Company:
    current = await get_company(db, user_id=user_id, company_id=company_id, goal_id=goal_id)
    previous_stage = current.stage

    values: dict[str, Any] = {"stage": new_stage.value}
    if _should_set_contacted_at(current.contacted_at, new_stage.value):
        values["contacted_at"] = datetime.now(UTC)

    updated = await companies_db.update_company(
        db, user_id=user_id, company_id=company_id, values=values, goal_id=goal_id
    )
    if updated is None:
        raise _COMPANY_NOT_FOUND
    if previous_stage != new_stage.value:
        await today_item_states_db.clear_for_company(
            db, user_id=user_id, company_id=company_id, goal_id=goal_id
        )
        await db.commit()
    return updated


async def update_notes(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, notes: str | None
) -> Company:
    updated = await companies_db.update_company(
        db, user_id=user_id, company_id=company_id, values={"notes": notes}, goal_id=goal_id
    )
    if updated is None:
        raise _COMPANY_NOT_FOUND
    return updated


async def save_matched_company(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    domain: str,
    matched_role_title: str | None,
    matched_role_url: str | None,
    matched_posted_text: str | None,
    fit_score: int | None = None,
    fit_reasons: list[str] | None = None,
    verified_via: str | None = None,
    match_source: str | None = None,
    match_facts: dict[str, Any] | None = None,
    company_name: str | None = None,
) -> Company:
    """A company the match pipeline found, saved before its research so the
    person sees it at once: no research run yet, which the company page
    already shows as not researched. Research saves onto the same row."""
    company = await companies_db.upsert_company(
        db,
        user_id=user_id,
        domain=domain,
        values={
            "matched_role_title": matched_role_title,
            "matched_role_url": matched_role_url,
            "matched_posted_text": matched_posted_text,
            "fit_score": fit_score,
            "fit_reasons": fit_reasons,
            "verified_via": verified_via,
            "match_source": match_source,
            "match_facts": match_facts,
        },
        goal_id=goal_id,
    )
    # Until its own site is read, the name the search gave beats a bare domain.
    if company_name and not company.homepage_title:
        company.homepage_title = company_name
    await db.commit()
    return company


async def save_candidate(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, candidate: MatchCandidate
) -> Company:
    """A match and all that was worked out about it. The first picks and the spares
    that replace them both come through here, so none is saved without its score."""
    return await save_matched_company(
        db,
        user_id=user_id,
        goal_id=goal_id,
        domain=candidate.domain,
        matched_role_title=candidate.matched_role_title,
        matched_role_url=candidate.matched_role_url,
        matched_posted_text=candidate.matched_posted_text,
        fit_score=candidate.fit_score,
        fit_reasons=candidate.fit_reasons or None,
        verified_via=candidate.verified_via,
        match_source=candidate.match_source,
        match_facts=candidate.facts.model_dump(mode="json"),
        company_name=candidate.company_name,
    )


async def discard_unresearched_match(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> bool:
    """A match whose research failed and was replaced by a spare. Only a
    company with no research at all goes, never one the person worked on."""
    removed = await companies_db.delete_if_unresearched(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    await db.commit()
    return removed


async def get_overview_stats(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, contacted_window_days: int
) -> OverviewStats:
    rows = await companies_db.list_stage_rows_for_overview(db, user_id=user_id, goal_id=goal_id)

    by_stage: dict[str, int] = {stage.value: 0 for stage in CompanyStage}
    contacted_within_window = 0
    contacted_within_prior_window = 0
    now = datetime.now(UTC)
    window_cutoff = now - timedelta(days=contacted_window_days)
    prior_cutoff = window_cutoff - timedelta(days=contacted_window_days)

    # Zero-filled so the chart has no gaps for weeks with nothing added.
    current_week_start = _week_start(now)
    week_starts = [
        current_week_start - timedelta(weeks=offset)
        for offset in range(WEEKLY_TREND_WEEKS - 1, -1, -1)
    ]
    weekly_counts: dict[date, int] = {week: 0 for week in week_starts}
    earliest_week = week_starts[0]

    for stage, contacted_at, created_at in rows:
        if stage in by_stage:
            by_stage[stage] += 1

        if contacted_at is not None:
            if contacted_at >= window_cutoff:
                contacted_within_window += 1
            elif contacted_at >= prior_cutoff:
                contacted_within_prior_window += 1

        week = _week_start(created_at)
        if week >= earliest_week:
            weekly_counts[week] += 1

    return OverviewStats(
        total_companies=len(rows),
        by_stage=by_stage,
        contacted_window_days=contacted_window_days,
        contacted_within_window=contacted_within_window,
        contacted_within_prior_window=contacted_within_prior_window,
        companies_by_week=[
            WeeklyCompanyCount(week_start=week, count=weekly_counts[week]) for week in week_starts
        ],
    )
