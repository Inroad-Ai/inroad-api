"""The user-scoped tools inroad-agents calls. Each answers at once; anything
slow stays a background job. Every query is filtered by the user id."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_agent_observability.identity import user_identity
from app.core.errors import AppError
from app.core.settings import settings
from app.db import llm_assignments as llm_assignments_db
from app.db import outreach as outreach_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.db import profiles as profiles_db
from app.goals import db as goals_db
from app.goals import dispatch
from app.goals import runs as goal_runs
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate, GoalUpdate
from app.journeys.job_seeker import service as job_seeker_service
from app.models.company import Company
from app.models.goal import Goal
from app.models.pipeline_run import PipelineRun
from app.models.profile import Profile
from app.outreach_writer import compose
from app.pipelines.founder_customers.db import founder_products as founder_products_db
from app.pipelines.founder_customers.services import agent_stages as founder_stages
from app.pipelines.job_seeker.schemas.readiness import QuestionAnswers
from app.pipelines.job_seeker.services import readiness as readiness_service
from app.pipelines.meet_people.services import agent_stage as meet_stage
from app.pipelines.state import ProfileSnapshot
from app.schemas.agents import (
    CompanyStatus,
    DraftStarted,
    GoalBrief,
    GoalUpdateIn,
    LLMChoiceOut,
    MatchesIn,
    PeopleOutcome,
    ProfileBrief,
    ProfileDetailsIn,
    ReadinessBrief,
    SavedCompany,
    SearchPreferencesIn,
    SearchPreferencesOut,
    UserContext,
)
from app.schemas.company import CompanyStage
from app.schemas.profile_found import ProfileFoundOut
from app.schemas.today import TodayItem, TodayKind
from app.services import (
    agent_research,
    career_fields,
    goal_research,
    match_ready_email,
    outreach_meet,
    profile_edits,
    profile_found,
)
from app.services import companies as companies_service
from app.services import contacts as contacts_service
from app.services import matching as matching_service
from app.services import outreach as outreach_service
from app.services import profile as profile_service
from app.services import settings as settings_service
from app.services import today as today_service
from app.services.agent_runs import SEEN
from app.services.connectors import connections as connections_service
from app.services.connectors import enrichment
from app.services.match_fit import experience_years

logger = logging.getLogger(__name__)

AGENTS = "inroad-agents"
# How a company saved by agents is marked (companies.verified_via).
VERIFIED_VIA = "agents"
_SAVED_LIMIT = 50
# Each research also starts a sourcing people run (10 an hour): a save researches its best few.
RESEARCHED_PER_SAVE = 6
# Only job-seeker matches feed Today and drafts; founder customers have their own results screen.
_RESEARCHED_JOURNEY = agent_research.RESEARCHED_JOURNEY

RUN_NOT_HANDED_OFF = AppError(
    "run_not_handed_off", "This run is not one agents was asked to work on.", status_code=404
)


async def context(db: AsyncSession, *, user_id: UUID) -> UserContext:
    snapshot = await profile_service.find_snapshot(db, user_id=user_id)
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    goals = await goals_db.list_goals(db, user_id=user_id)
    rows = await db.execute(
        select(Company.domain, Company.homepage_title, Company.stage, Company.goal_id)
        .where(Company.user_id == user_id)
        .order_by(Company.created_at.desc())
        .limit(_SAVED_LIMIT)
    )
    return UserContext(
        profile=_profile_brief(snapshot, profile) if snapshot else None,
        goals=[await _goal_brief(db, user_id=user_id, goal=g) for g in goals],
        saved_companies=[
            SavedCompany(domain=d, name=n, stage=s, goal_id=g) for d, n, s, g in rows.all()
        ],
        nightly_drafts=(await settings_service.get_settings(db, user_id=user_id)).routine.enabled,
        readiness=(
            await _readiness(db, user_id=user_id)
            if any(g.journey == _RESEARCHED_JOURNEY for g in goals)
            else None
        ),
        user=await user_identity(db, user_id=user_id),
    )


async def _goal_brief(db: AsyncSession, *, user_id: UUID, goal: Goal) -> GoalBrief:
    """A founder goal's intent is emptied once its products exist, so agents get
    the product the search would use, read without changing anything."""
    brief = GoalBrief.model_validate(goal, from_attributes=True)
    if goal.journey != "founder" or brief.intent:
        return brief
    products = await founder_products_db.list_products(db, user_id=user_id, goal_id=goal.id)
    if not products:
        return brief
    asked = [p for p in products if p.brief_requested_at is not None]
    product = max(asked, key=lambda p: p.brief_requested_at) if asked else products[0]
    return brief.model_copy(update={"intent": product.intent})


def _profile_brief(snapshot: ProfileSnapshot, profile: Profile | None) -> ProfileBrief:
    field, _ = career_fields.field_of(snapshot)
    filled = {
        "linkedin": profile and profile.linkedin_url,
        "github": profile and profile.github_url,
        "website": profile and profile.portfolio_url,
        "x": profile and profile.x_url,
        "phone": profile and profile.phone,
        "photo": profile and profile.photo_url,
        "about": snapshot.summary,
        "experience": snapshot.work_history,
        "projects": snapshot.projects,
        "education": snapshot.education,
    }
    return ProfileBrief.model_validate(
        {
            **snapshot.model_dump(),
            "experience_years": experience_years(snapshot),
            "career_field": field.key if field else None,
            "field_label": field.label if field else None,
            "headline": profile.headline if profile else None,
            "company": profile.company if profile else None,
            "filled": [name for name, value in filled.items() if value],
        }
    )


async def _readiness(db: AsyncSession, *, user_id: UUID) -> ReadinessBrief | None:
    if not settings.job_seeker_readiness_enabled:
        return None
    found = await readiness_service.get_readiness(db, user_id=user_id)
    return ReadinessBrief(
        score=found.score, level=found.level, asks=[q.prompt for q in found.questions][:3]
    )


# What Ask may set, and the profile column each one is stored in.
_DETAIL_COLUMNS = {
    "first_name": "first_name",
    "last_name": "last_name",
    "headline": "headline",
    "company": "company",
    "location": "location",
    "phone": "phone",
    "linkedin_url": "linkedin_url",
    "github_url": "github_url",
    "website_url": "portfolio_url",
    "x_url": "x_url",
}


async def update_profile_details(
    db: AsyncSession, *, user_id: UUID, body: ProfileDetailsIn
) -> ProfileBrief:
    """Field, specialties, shifts and years are saved through the readiness answers,
    so chat and the profile page check them the same way. The rest changes only what
    was sent."""
    if await profiles_db.get_profile_by_user_id(db, user_id=user_id) is None:
        raise profile_edits.PROFILE_REQUIRED
    # First, so a name that matches nothing fails before anything is saved.
    await profile_edits.apply(
        db,
        user_id=user_id,
        columns={
            column: value or None
            for name, column in _DETAIL_COLUMNS.items()
            if (value := getattr(body, name)) is not None
        },
        lists=profile_edits.ListChanges(
            summary=body.summary,
            add_skills=body.add_skills or (),
            remove_skills=body.remove_skills or (),
            add_projects=body.add_projects or (),
            remove_projects=body.remove_projects or (),
            add_experience=body.add_experience or (),
            remove_experience=body.remove_experience or (),
        ),
    )
    answers: dict[str, Any] = {}
    if "career_field" in body.model_fields_set:
        answers["field"] = body.career_field
    if body.specialties is not None:
        answers["specialties"] = body.specialties
    if body.shifts is not None:
        answers["shifts"] = body.shifts
    if body.years is not None:
        answers["years"] = body.years
    if answers:
        await readiness_service.save_answers(
            db, user_id=user_id, answers=QuestionAnswers.model_validate(answers)
        )
    profile = await profile_service.get_profile(db, user_id=user_id)
    return _profile_brief(profile_service.snapshot(profile), profile)


async def profile_found_for_ask(db: AsyncSession, *, user_id: UUID) -> ProfileFoundOut:
    """What the lookup offers, starting one when there is none or it is a day old."""
    found = await profile_found.get(db, user_id=user_id)
    stale = found.checked_at is not None and found.checked_at < datetime.now(UTC) - timedelta(
        days=1
    )
    if found.status in ("never", "failed") or (found.status == "ready" and stale):
        return await profile_found.refresh(db, user_id=user_id)
    return found


async def llm_choice(db: AsyncSession, *, user_id: UUID, purpose: str) -> LLMChoiceOut:
    """The same rules as llm_resolver: no assignment or a deleted key means the
    platform default; a key marked invalid keeps failing until the user fixes it."""
    assignment = await llm_assignments_db.get_assignment(db, user_id=user_id, purpose=purpose)
    if assignment is None:
        return LLMChoiceOut(source="platform")
    status = await connections_service.get_connection_status(
        db, user_id=user_id, provider=assignment.provider
    )
    if status is None:
        return LLMChoiceOut(source="platform")
    key = await connections_service.get_decrypted_key(
        db, user_id=user_id, provider=assignment.provider
    )
    if not key:
        raise AppError(
            "llm_user_key_rejected",
            f"Your {assignment.provider} API key was rejected. Update it in Integrations.",
            status_code=409,
        )
    return LLMChoiceOut(
        source="user", provider=assignment.provider, model=assignment.model, api_key=key
    )


async def key_rejected(db: AsyncSession, *, user_id: UUID, purpose: str) -> None:
    assignment = await llm_assignments_db.get_assignment(db, user_id=user_id, purpose=purpose)
    if assignment is not None:
        await connections_service.mark_connection_invalid(
            db, user_id=user_id, provider=assignment.provider
        )


async def create_goal(db: AsyncSession, *, user_id: UUID, body: GoalCreate) -> GoalBrief:
    goal = await goals_service.create_goal(db, user_id=user_id, body=body)
    await db.commit()
    # Built first: a lost start race rolls back and expires the goal.
    created = GoalBrief.model_validate(goal, from_attributes=True)
    await goal_runs.start_first_search(db, user_id=user_id, goal=goal)
    await goal_research.start_on_create(user_id=user_id, goal=created)
    return created


async def update_goal(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: GoalUpdateIn
) -> GoalBrief:
    """Changes a goal the person already has. The default job search is kept in
    step with the profile on every read, so its target roles are saved there too."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if body.status is not None:
        # The same rules as the goal page's buttons, the active goal limit included.
        change = {
            "paused": goals_service.pause_goal,
            "active": goals_service.resume_goal,
            "finished": goals_service.finish_goal,
        }[body.status]
        goal = await change(db, user_id=user_id, goal_id=goal_id)
        if body.title is None and body.target_roles is None:
            await db.commit()
            return GoalBrief.model_validate(goal, from_attributes=True)
    intent: dict[str, list[str]] | None = None
    if body.target_roles is not None:
        if goal.journey != job_seeker_service.JOURNEY:
            raise AppError(
                "target_roles_job_goal_only",
                "Only a job search has target roles.",
                status_code=422,
            )
        intent = {"target_roles": body.target_roles}
        default = await job_seeker_service.find_default_goal(db, user_id=user_id)
        if default is not None and default.id == goal.id:
            await _save_profile_fields(
                db, user_id=user_id, values={"target_roles": body.target_roles}
            )
    updated = await goal_runs.edit_goal(
        db, user_id=user_id, goal_id=goal_id, body=GoalUpdate(title=body.title, intent=intent)
    )
    await db.commit()
    return GoalBrief.model_validate(updated, from_attributes=True)


async def _save_profile_fields(
    db: AsyncSession, *, user_id: UUID, values: dict[str, Any]
) -> Profile:
    profile = await profiles_db.update_profile_fields(db, user_id=user_id, values=values)
    if profile is None:
        raise AppError("profile_required", "Finish your profile first.", status_code=409)
    return profile


async def update_search_preferences(
    db: AsyncSession, *, user_id: UUID, body: SearchPreferencesIn
) -> SearchPreferencesOut:
    """Saves the changed preferences on the profile (the source of truth) and on
    each active job search, which searches again."""
    changes: dict[str, Any] = {
        key: [getattr(v, "value", v) for v in value] if isinstance(value, list) else value
        for key, value in body.model_dump(exclude_unset=True).items()
        if value is not None
    }
    profile = await _save_profile_fields(db, user_id=user_id, values=changes)
    for goal in await goals_db.list_goals(db, user_id=user_id):
        if goal.journey == job_seeker_service.JOURNEY and goal.status == "active":
            await goal_runs.edit_goal(
                db, user_id=user_id, goal_id=goal.id, body=GoalUpdate(intent=changes)
            )
    await db.commit()
    return SearchPreferencesOut(
        work_preference=list(profile.work_preference),
        regions=list(profile.regions),
        excluded_places=list(profile.excluded_places),
        location=profile.location,
    )


async def reorder_goals(db: AsyncSession, *, user_id: UUID, goal_ids: list[UUID]) -> None:
    await goals_db.set_priorities(db, user_id=user_id, ordered_ids=goal_ids)


async def save_matches(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: MatchesIn
) -> list[UUID]:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if body.run_id is not None:
        run = await handed_off_run(db, user_id=user_id, run_id=body.run_id)
        if run.goal_id != goal_id:
            raise RUN_NOT_HANDED_OFF
    ids = []
    unresearched: list[tuple[int, str]] = []
    for match in body.matches:
        company = await companies_service.save_matched_company(
            db,
            user_id=user_id,
            goal_id=goal_id,
            domain=match.domain.lower(),
            matched_role_title=match.matched_role_title,
            matched_role_url=match.matched_role_url,
            matched_posted_text=None,
            fit_score=match.fit_score,
            fit_reasons=match.fit_reasons or None,
            verified_via=VERIFIED_VIA,
            match_source=match.match_source,
        )
        ids.append(company.id)
        if company.profile_json is None:
            unresearched.append((match.fit_score or 0, company.domain))
    await db.commit()
    if body.run_id is not None:
        await _record_saved(db, run_id=body.run_id, company_ids=ids)
    if goal.journey == _RESEARCHED_JOURNEY:
        best_first = [domain for _, domain in sorted(unresearched, key=lambda m: -m[0])]
        await _start_research(user_id=user_id, goal_id=goal_id, domains=best_first)
    return ids


async def _start_research(*, user_id: UUID, goal_id: UUID, domains: list[str]) -> None:
    """Research the new matches on the worker, as the fixed match pipeline does:
    Today and the company page read their scores and details from it."""
    try:
        await agent_research.start(
            user_id=user_id, goal_id=goal_id, domains=domains[:RESEARCHED_PER_SAVE]
        )
    except Exception:  # noqa: BLE001 - the matches are saved; research can start from their pages
        logger.warning("agent match research did not start", exc_info=True)


async def _record_saved(db: AsyncSession, *, run_id: UUID, company_ids: list[UUID]) -> None:
    """The run's matches are read from its save_matches step (services/matching.py),
    as for the fixed pipeline; agents may save in several calls, so ids add up."""
    step = await pipeline_step_db.get_latest_step(
        db, pipeline_run_id=run_id, step_name="save_matches"
    )
    if step is None:
        step = await pipeline_step_db.start_step(
            db, pipeline_run_id=run_id, step_name="save_matches"
        )
    earlier = list((step.output or {}).get("saved_company_ids") or [])
    merged = list(dict.fromkeys([*earlier, *(str(i) for i in company_ids)]))
    await pipeline_step_db.finish_step(
        db, step_id=step.id, status="succeeded", output={"saved_company_ids": merged}
    )


async def handed_off_run(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> PipelineRun:
    """The capability check: agents may act only on a running run handed to it."""
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=run_id)
    if run is None or run.handed_off_to != AGENTS or run.status != "running":
        raise RUN_NOT_HANDED_OFF
    if not (run.params or {}).get(SEEN):
        await pipeline_run_db.merge_params(db, user_id=user_id, run_id=run_id, values={SEEN: True})
    return run


# Agents' own writer broke (not a refusal of the message): this service writes it.
_WRITER_FAILED = "writer_failed"
_FAILURES = {e.code: e.message for e in (compose.NOT_USABLE, outreach_meet.NO_PERSON_CONTEXT)} | {
    "source_failed": "A data source did not answer, so this stopped. Try again in a few minutes.",
    "save_failed": "The results could not be saved. Try again.",
}


def _failure_message(error_code: str | None) -> str:
    return _FAILURES.get(error_code or "", "This did not finish. Try again in a few minutes.")


async def _write_it_here(db: AsyncSession, *, user_id: UUID, run: PipelineRun) -> None:
    await pipeline_run_db.merge_params(db, user_id=user_id, run_id=run.id, values={"writer": "api"})
    await pipeline_run_db.take_back(db, user_id=user_id, run_id=run.id, pending=True)
    await db.refresh(run)
    await dispatch.try_dispatch(db, run)


async def _stage_failure(run: PipelineRun) -> str | None:
    """What a failed search stage said, which tells the person more than the
    agent's own code does (a rejected key, a feature that is off)."""
    if run.kind == "meet_people_find":
        return (await meet_stage.status(run_id=run.id)).get("message")
    if run.kind == "founder_customers":
        found = await founder_stages.status(run_id=run.id, stage="search")
        return found.get("message")
    return None


async def finish_run(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, status: str, error_code: str | None
) -> None:
    run = await handed_off_run(db, user_id=user_id, run_id=run_id)
    if run.kind == "outreach_draft" and error_code == _WRITER_FAILED:
        await _write_it_here(db, user_id=user_id, run=run)
        return
    error = None
    if status == "failed":
        error = await _stage_failure(run) or _failure_message(error_code)
    await pipeline_run_db.mark_finished(
        db, run_id=run_id, status=status, error=error, error_code=error_code
    )
    # The "matches ready" email is about company matches, not a founder's customers.
    if status == "completed" and run.goal_id is not None and run.kind == "company_match":
        result = await matching_service.get_match_run(
            db, user_id=user_id, goal_id=run.goal_id, run_id=run_id
        )
        await match_ready_email.send_if_first(
            db,
            user_id=user_id,
            goal_id=run.goal_id,
            run_id=run_id,
            ready=result.researched_company_ids,
        )


async def draft_today(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    limit: int,
    domains: list[str] | None = None,
) -> list[DraftStarted]:
    """Starts drafts for the top Today items that need one: a first message to
    a new company's contact, or the next follow-up where a sent message went
    quiet. Items with a draft already waiting are skipped. Drafts are never
    sent; they wait in Review."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != _RESEARCHED_JOURNEY:
        return []
    if domains is not None:
        return await _draft_for(db, user_id=user_id, goal_id=goal_id, domains=domains, limit=limit)
    # Research a quota dropped earlier is retried here, so those matches reach Today.
    unresearched = await db.scalars(
        select(Company.domain)
        .where(
            Company.user_id == user_id,
            Company.goal_id == goal_id,
            Company.verified_via == VERIFIED_VIA,
            ~agent_research.researched(),
        )
        .order_by(Company.fit_score.desc().nulls_last(), Company.domain)
        .limit(RESEARCHED_PER_SAVE)
    )
    await _start_research(user_id=user_id, goal_id=goal_id, domains=list(unresearched))
    queue = await today_service.queue(db, user_id=user_id, goal_id=goal_id)
    started: list[DraftStarted] = []
    for item in queue.items:
        if len(started) >= limit:
            break
        if item.kind not in _DRAFTED or item.contact is None or item.draft is not None:
            continue
        sequence = await _next_sequence(db, user_id=user_id, goal_id=goal_id, item=item)
        if sequence is None:
            continue
        try:
            await outreach_service.start_outreach_draft_run(
                db,
                user_id=user_id,
                goal_id=goal_id,
                person_id=item.contact.person_id,
                sequence_index=sequence,
            )
        except AppError as exc:  # closed to outreach, follow-up limit: the next item gets the slot
            logger.info("daily draft skipped for %s: %s", item.domain, exc.code)
            continue
        started.append(
            DraftStarted(domain=item.domain, kind=item.kind.value, sequence_index=sequence)
        )
    if len(started) < limit:
        # Today needs a matched role for a reach-out; researched fits without one still count.
        fits = await db.scalars(
            select(Company.domain)
            .where(
                Company.user_id == user_id,
                Company.goal_id == goal_id,
                Company.stage == CompanyStage.researched.value,
                Company.primary_contact_id.is_not(None),
                Company.domain.not_in([s.domain for s in started]),
            )
            .order_by(Company.fit_score.desc().nulls_last(), Company.domain)
            .limit(limit * 5)
        )
        started += await _draft_for(
            db, user_id=user_id, goal_id=goal_id, domains=list(fits), limit=limit - len(started)
        )
    return started


_DRAFTED = (TodayKind.reach_out, TodayKind.follow_up)


async def _next_sequence(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, item: TodayItem
) -> int | None:
    if item.kind is TodayKind.reach_out:
        return 0
    assert item.contact is not None
    drafts = await outreach_db.list_drafts(
        db, user_id=user_id, person_id=item.contact.person_id, goal_id=goal_id
    )
    sent = [d.sequence_index for d in drafts if d.sent_at is not None]
    return max(sent) + 1 if sent else None


async def company_status(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, domains: list[str]
) -> list[CompanyStatus]:
    """Whether each of the goal's companies is researched yet and has someone
    to write to; domains the goal doesn't hold are left out."""
    rows = await db.execute(
        select(Company.domain, agent_research.researched(), Company.primary_contact_id)
        .where(
            Company.user_id == user_id,
            Company.goal_id == goal_id,
            Company.domain.in_([d.lower() for d in domains]),
        )
        .order_by(Company.domain)
    )
    found = rows.all()
    research = await agent_research.current(
        user_id=user_id, goal_id=goal_id, domains=[d for d, _, _ in found]
    )
    by_domain = {
        d: CompanyStatus(
            domain=d,
            researched=bool(r),
            has_contact=c is not None,
            research=agent_research.DONE if r else research.get(d, "none"),
        )
        for d, r, c in found
    }
    return [by_domain[d.lower()] for d in domains if d.lower() in by_domain]


async def _draft_for(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, domains: list[str], limit: int
) -> list[DraftStarted]:
    """A first message to the contact at each company a project asked for, best
    fit first. The person chose these, so Today's fit score isn't required; a
    contact who already has a draft, sent or not, is left alone."""
    rows = await db.execute(
        select(Company.domain, Company.primary_contact_id)
        .where(
            Company.user_id == user_id,
            Company.goal_id == goal_id,
            Company.domain.in_([d.lower() for d in domains]),
            Company.primary_contact_id.is_not(None),
        )
        .order_by(Company.fit_score.desc().nulls_last(), Company.domain)
    )
    started: list[DraftStarted] = []
    for domain, person_id in rows.all():
        if len(started) >= limit:
            break
        if await outreach_db.list_drafts(db, user_id=user_id, person_id=person_id, goal_id=goal_id):
            continue
        try:
            await outreach_service.start_outreach_draft_run(
                db, user_id=user_id, goal_id=goal_id, person_id=person_id, sequence_index=0
            )
        except AppError as exc:  # closed to outreach: the next company gets the slot
            logger.info("project draft skipped for %s: %s", domain, exc.code)
            continue
        started.append(DraftStarted(domain=domain, kind="reach_out", sequence_index=0))
    return started


async def find_people(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, domains: list[str]
) -> list[PeopleOutcome]:
    """For the goal's researched companies whose own site named nobody to write
    to: one Hunter domain search each with the user's own key (counted against
    their monthly lookup cap), then Apollo or Hunter for the pick's email. A
    company that already has a contact is left alone; nothing is spent without
    a key."""
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    credentials = await enrichment.resolve_credentials(db, user_id=user_id)
    wanted = [d.lower() for d in domains]
    rows = await db.execute(
        select(
            Company.domain, Company.id, Company.primary_contact_id, agent_research.researched()
        ).where(Company.user_id == user_id, Company.goal_id == goal_id, Company.domain.in_(wanted))
    )
    companies = {d: (cid, contact, done) for d, cid, contact, done in rows.all()}
    out: list[PeopleOutcome] = []
    capped = False
    for domain in wanted:
        company = companies.get(domain)
        if company is not None and company[1] is not None:
            out.append(PeopleOutcome(domain=domain, outcome="had_contact"))
        elif "hunter" not in credentials:
            out.append(PeopleOutcome(domain=domain, outcome="no_key"))
        elif company is None or not company[2]:
            out.append(PeopleOutcome(domain=domain, outcome="not_researched"))
        elif capped:
            out.append(PeopleOutcome(domain=domain, outcome="cap_reached"))
        else:
            outcome = await _look_up(db, user_id=user_id, goal_id=goal_id, company_id=company[0])
            capped = outcome == "cap_reached"
            out.append(PeopleOutcome(domain=domain, outcome=outcome))
    return out


async def _look_up(db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID) -> str:
    try:
        await contacts_service.find_more_contacts(
            db, user_id=user_id, goal_id=goal_id, company_id=company_id
        )
        await contacts_service.enrich_first_pick(
            db, user_id=user_id, goal_id=goal_id, company_id=company_id
        )
        await db.commit()
    except AppError as exc:
        await db.rollback()
        if exc.code == "enrichment_cap_reached":
            return "cap_reached"
        logger.info("people lookup failed: %s", exc.code)
        return "failed"
    contact = await db.scalar(
        select(Company.primary_contact_id).where(
            Company.user_id == user_id, Company.id == company_id
        )
    )
    return "found" if contact is not None else "no_one"
