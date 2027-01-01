"""Keeps one score per saved job. Discovery scores a posting before it is read in
full; once research has read it, or the person changes their profile or a rating,
the saved score, reasons and facts are worked out again here, by the same rule the
company page uses. Every page then shows the saved score, so none disagrees."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.db import companies as companies_db
from app.db import research_run as research_run_db
from app.models.company import Company
from app.pipelines.state import ProfileSnapshot
from app.schemas.dossier import CompanyDossier, RolePosting
from app.schemas.job_match import JobFacts
from app.services import match_facts, match_ratings, role_fit
from app.services.match_discovery import fit_reasons
from app.services.preference_fit import RoleRules
from app.services.profile import find_snapshot
from app.services.role_fit import FittingRole

logger = logging.getLogger(__name__)

JOB = "rescore_matches"
# Several edits in a row (a profile form, a few ratings) are one rescore.
_DELAY_SECONDS = 2
_BATCH = 20
_MAX_REASONS = 4
# Lines the opportunity index wrote about where a job was seen: proof, not score.
_PROOF = ("Open role on their own job board", "Hiring post on", "Funding news")


def matched_role(company: Company, fitting: list[FittingRole]) -> FittingRole | None:
    """The job this row was saved for, among the ones that fit: its own link, else
    its exact title. None for another job, whose score is not this one's."""
    if company.matched_role_url:
        same = next((r for r in fitting if r.url == company.matched_role_url), None)
        if same is not None:
            return same
    title = (company.matched_role_title or "").strip().lower()
    return next((r for r in fitting if title and r.title.strip().lower() == title), None)


def rescored(
    company: Company, postings: list[RolePosting], profile: ProfileSnapshot, rules: RoleRules
) -> dict[str, Any] | None:
    """The row's new values, or None to leave it: the job was not read, or no
    longer fits, and an old score with its date beats an invented one."""
    if not company.matched_role_title:
        return None
    role = matched_role(company, role_fit.fitting_roles(profile, postings, rules))
    if role is None:
        return None
    posting = next(p for p in postings if role_fit.role_key(p) == role.key)
    before = JobFacts.model_validate(company.match_facts or {})
    read = role_fit.as_discovered(posting)
    if before.workplace and match_facts.workplace_of(read) is None:
        # Known to be remote from the first read: its city is then nowhere to move to.
        read = read.model_copy(update={"workplace_type": before.workplace})
    seen = match_facts.facts(read, role.match, profile)
    proof = [line for line in company.fit_reasons or [] if line.startswith(_PROOF)]
    return {
        "fit_score": role.match.score,
        "fit_reasons": [
            *proof[:1],
            *fit_reasons(role.match, "" if seen.other_city else role.reason),
        ][:_MAX_REASONS],
        # Research may say less than the first read did: what it leaves out is kept.
        "match_facts": JobFacts(
            place=seen.place or before.place,
            workplace=seen.workplace or before.workplace,
            salary=seen.salary or before.salary,
            office_days=seen.office_days or before.office_days,
            gap=seen.gap,
            other_city=seen.other_city,
        ).model_dump(mode="json"),
    }


async def rescore_one(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company: Company, dossier: CompanyDossier
) -> None:
    """Runs inside save_research_result's transaction and does not commit."""
    profile = await find_snapshot(db, user_id=user_id)
    if profile is None or dossier.hiring is None:
        return
    taught = await match_ratings.taught(db, user_id=user_id, goal_id=goal_id)
    values = rescored(company, dossier.hiring.role_postings, profile, taught.at(company.id))
    for name, value in (values or {}).items():
        setattr(company, name, value)


async def rescore_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> int:
    """Every matched job of one search. Its rows keep their updated_at: a new score
    is not news about the company."""
    profile = await find_snapshot(db, user_id=user_id)
    if profile is None:
        return 0
    taught = await match_ratings.taught(db, user_id=user_id, goal_id=goal_id)
    rows = await companies_db.list_matched(db, user_id=user_id, goal_id=goal_id)
    changed = 0
    for start in range(0, len(rows), _BATCH):
        batch = rows[start : start + _BATCH]
        raw = await research_run_db.latest_raw_by_company(
            db, user_id=user_id, company_ids=[row.id for row in batch], goal_id=goal_id
        )
        for row in batch:
            if row.id not in raw:
                continue
            hiring = CompanyDossier.model_validate(raw[row.id]).hiring
            values = rescored(
                row, hiring.role_postings if hiring else [], profile, taught.at(row.id)
            )
            if values and any(getattr(row, name) != value for name, value in values.items()):
                await companies_db.set_match(db, company_id=row.id, user_id=user_id, values=values)
                changed += 1
        await db.commit()
    return changed


async def request(user_id: UUID, goal_id: UUID | None = None) -> None:
    """Asks the worker for a rescore of one job search, or of all of them. Best
    effort: the change that called for it is saved either way."""
    try:
        await get_arq_pool().enqueue_job(
            JOB,
            str(user_id),
            str(goal_id) if goal_id else None,
            _job_id=f"{JOB}:{user_id}:{goal_id or 'all'}",
            _defer_by=_DELAY_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - the caller's own change is saved
        logger.warning("rescore not queued: %s", type(exc).__name__)
