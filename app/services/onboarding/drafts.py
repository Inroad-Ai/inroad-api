from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import settings
from app.db import onboarding_drafts as drafts_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.db import profiles as profiles_db
from app.db import users as users_db
from app.jobs.timeouts import STALE_RUN_AFTER
from app.models.onboarding_draft import OnboardingDraft
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.schemas.onboarding import (
    ROW_KEYS,
    ConfirmedAnswers,
    DraftResume,
    DraftRow,
    FoundRow,
    LookupSource,
    OnboardingDraftIn,
    OnboardingDraftOut,
)
from app.services.onboarding import intake_state, lookup
from app.services.onboarding.basis import basis_for
from app.services.onboarding.sources import domain_site, google
from app.services.pipeline_runs import start_run

logger = logging.getLogger(__name__)

LOOKUP_KIND = "onboarding_lookup"
LOOKUP_JOB = "onboarding_lookup_job"

# The lookup's steps, in the order it runs them.
_JOB_SOURCES = ("company_site", "github", "gravatar", "personal_site")
_WAITING_SOURCES = ("company_site", "github", "gravatar")

_IN_PROGRESS = AppError("lookup_in_progress", "The lookup is still running.", status_code=409)
_NO_DRAFT = AppError("onboarding_draft_not_found", "Nothing to look up again.", status_code=404)

# A working worker starts the lookup within seconds. Still waiting after this, no worker took it.
_PICKUP_LIMIT = timedelta(seconds=30)


def _ttl() -> timedelta:
    return timedelta(hours=settings.onboarding_draft_ttl_hours)


async def start_lookup(db: AsyncSession, *, user_id: UUID, google_name: str | None = None) -> None:
    """Called once an address is proven. Never raises: a lookup that cannot
    start leaves a draft the person fills in by hand."""
    try:
        if await profiles_db.get_profile_by_user_id(db, user_id=user_id) is not None:
            return
        name = google.name_row(google_name)
        await drafts_db.start_draft(
            db,
            user_id=user_id,
            found=lookup.rows_as_json([name] if name else []),
            ttl=_ttl(),
        )
        if not settings.onboarding_lookup_enabled:
            await drafts_db.set_status(
                db, user_id=user_id, status="nothing" if not name else "thin"
            )
            return
        run = await start_run(
            db, user_id=user_id, kind=LOOKUP_KIND, job_name=LOOKUP_JOB, job_args=(str(user_id),)
        )
        await drafts_db.set_run(db, user_id=user_id, run_id=run.id)
    except Exception:  # noqa: BLE001 - sign-in must not depend on the lookup
        await db.rollback()
        logger.exception("onboarding lookup could not start")
        await drafts_db.set_status(db, user_id=user_id, status="failed")


async def retry_lookup(db: AsyncSession, *, user_id: UUID) -> OnboardingDraftOut:
    draft = await _live_draft(db, user_id=user_id)
    if draft is None:
        raise _NO_DRAFT
    if draft.lookup_status == "pending" and not await _run_failed(db, draft, user_id=user_id):
        raise _IN_PROGRESS
    stuck = (
        await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=draft.run_id)
        if draft.run_id is not None
        else None
    )
    if stuck is not None and stuck.status in ("pending", "running"):
        # A stuck run still counts as active, so a new one would not start while it is open.
        await pipeline_run_db.mark_finished(
            db,
            run_id=stuck.id,
            status="failed",
            error="The lookup did not finish.",
            error_code="lookup_stuck",
        )
    kept = [item for item in draft.found if item.get("key") == "name"]
    await drafts_db.start_draft(db, user_id=user_id, found=kept, ttl=_ttl())
    run = await start_run(
        db, user_id=user_id, kind=LOOKUP_KIND, job_name=LOOKUP_JOB, job_args=(str(user_id),)
    )
    await drafts_db.set_run(db, user_id=user_id, run_id=run.id)
    return await get_draft(db, user_id=user_id)  # type: ignore[return-value]


async def live_draft(db: AsyncSession, *, user_id: UUID) -> OnboardingDraft | None:
    """The person's draft, or None when it is gone or past its time."""
    return await _live_draft(db, user_id=user_id)


async def _live_draft(db: AsyncSession, *, user_id: UUID) -> OnboardingDraft | None:
    draft = await drafts_db.get_draft(db, user_id=user_id)
    if draft is not None and draft.expires_at <= datetime.now(UTC):
        await drafts_db.delete_draft(db, user_id=user_id)
        return None
    return draft


async def get_draft(db: AsyncSession, *, user_id: UUID) -> OnboardingDraftOut | None:
    draft = await _live_draft(db, user_id=user_id)
    if draft is None:
        return None
    out = _present(draft, lookup_failed=await _run_failed(db, draft, user_id=user_id))
    sources = await _sources(db, draft, user_id=user_id, pending=out.lookup_status == "pending")
    return out.model_copy(update={"sources": sources})


async def _sources(
    db: AsyncSession, draft: OnboardingDraft, *, user_id: UUID, pending: bool
) -> list[LookupSource]:
    """Each place the lookup reads, from its steps. A source with no step yet shows as
    waiting only while the lookup runs and only if it will run; the personal site is
    only known once GitHub or Gravatar names it, so it shows once its step exists."""
    sources: list[LookupSource] = []
    if any(item.get("key") == "name" and item.get("source") == "connected" for item in draft.found):
        sources.append(LookupSource(key="google", state="found", keys=["name"]))

    steps: dict[str, PipelineStep] = {}
    if draft.run_id is not None:
        # Oldest first, so a step that ran twice shows its latest row.
        for step in await pipeline_step_db.list_steps(db, pipeline_run_id=draft.run_id):
            steps[step.step_name] = step

    missing = {key for key in _WAITING_SOURCES if key not in steps}
    waiting = await _will_run(db, user_id=user_id, keys=missing) if pending and missing else set()
    for key in _JOB_SOURCES:
        step = steps.get(key)
        if step is not None:
            sources.append(_from_step(key, step, pending=pending))
        elif key in waiting:
            sources.append(LookupSource(key=key, state="waiting"))
    return sources


def _from_step(key: str, step: PipelineStep, *, pending: bool) -> LookupSource:
    output = step.output or {}
    if step.status == "started":
        # A lookup that died leaves its step started for good, so it reads as nothing.
        return LookupSource(key=key, state="reading" if pending else "nothing")
    if step.status == "succeeded" and output.get("rows", 0) > 0:
        return LookupSource(key=key, state="found", keys=list(output.get("keys", [])))
    return LookupSource(key=key, state="nothing")


async def _will_run(db: AsyncSession, *, user_id: UUID, keys: set[str]) -> set[str]:
    """The same checks `lookup.run_lookup` makes, on the account email from the user row."""
    running: set[str] = set()
    if "company_site" in keys and await _company_site_runs(db, user_id=user_id):
        running.add("company_site")
    if settings.onboarding_person_lookup_enabled:
        running |= keys & {"github", "gravatar"}
    return running


async def _company_site_runs(db: AsyncSession, *, user_id: UUID) -> bool:
    user = await users_db.get_user_by_id(db, user_id=user_id)
    if user is None or domain_site.work_domain(user.email) is None:
        return False
    client = lookup.build_client()
    if client is None:
        return False
    await client.aclose()
    return True


async def _run_failed(db: AsyncSession, draft: OnboardingDraft, *, user_id: UUID) -> bool:
    """A job that died leaves the draft pending; its run says it failed, or it is stuck."""
    if draft.lookup_status != "pending" or draft.run_id is None:
        return False
    run = await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=draft.run_id)
    if run is None:
        return False
    return run.status == "failed" or _stuck(run, now=datetime.now(UTC))


def _stuck(run: PipelineRun, *, now: datetime) -> bool:
    """A run no worker took, or one past its time limit, never finishes by itself. The sweep
    fails it too, but the sweep runs on the same worker, so it never comes when that is down."""
    if run.status == "pending" and run.started_at is None:
        return run.created_at < now - _PICKUP_LIMIT
    if run.status == "running" and run.started_at is not None:
        return run.started_at < now - STALE_RUN_AFTER[LOOKUP_KIND]
    return False


def present(draft: OnboardingDraft, *, lookup_failed: bool = False) -> OnboardingDraftOut:
    return _present(draft, lookup_failed=lookup_failed)


def _present(draft: OnboardingDraft, *, lookup_failed: bool) -> OnboardingDraftOut:
    found = {item["key"]: FoundRow.model_validate(item) for item in draft.found}
    edits: dict[str, Any] = draft.draft or {}
    typed: dict[str, str | None] = edits.get("rows", {})

    rows: list[DraftRow] = []
    for key in ROW_KEYS:
        row = found.get(key)
        if key in typed and (row is None or typed[key] != row.value):
            rows.append(DraftRow(key=key, value=typed[key], source="told", basis="told"))
        elif row is not None:
            rows.append(
                DraftRow(
                    **row.model_dump(),
                    basis=basis_for(source=row.source, source_name=row.source_name),
                )
            )

    about_row = found.get("about")
    name_row = found.get("name")
    name = edits.get("name", name_row.value if name_row else None)
    return OnboardingDraftOut(
        lookup_status="failed" if lookup_failed else draft.lookup_status,
        name=name,
        rows=rows,
        step=draft.step,
        about=draft.about or (about_row.value if about_row and draft.step <= 2 else ""),
        goal=draft.goal,
        journey=draft.journey,
        confirmed=ConfirmedAnswers.model_validate(edits["confirmed"])
        if edits.get("confirmed")
        else None,
        resume=DraftResume.model_validate(edits["resume"]) if edits.get("resume") else None,
        **intake_state.resume_fields(draft.intake),
    )


def _resume_to_keep(
    stored: dict[str, Any] | None, sent: DraftResume | None
) -> dict[str, Any] | None:
    """The whole draft column is replaced on save, so an omitted resume must be carried over."""
    if sent is None:
        return stored
    if sent.is_empty():
        return None
    return sent.model_dump(mode="json")


async def save_draft(
    db: AsyncSession, *, user_id: UUID, body: OnboardingDraftIn
) -> OnboardingDraftOut:
    draft = await _live_draft(db, user_id=user_id)
    if draft is None:
        # A person who skipped the lookup still gets a draft to resume.
        draft = await drafts_db.start_draft(db, user_id=user_id, found=[], ttl=_ttl())
        await drafts_db.set_status(db, user_id=user_id, status="nothing")
    resume = _resume_to_keep((draft.draft or {}).get("resume"), body.resume)
    await drafts_db.save_edits(
        db,
        user_id=user_id,
        values={
            "draft": {
                "name": (body.name or "").strip() or None,
                "rows": {row.key: row.value for row in body.rows},
                "confirmed": body.confirmed.model_dump(mode="json") if body.confirmed else None,
                "resume": resume,
            },
            "step": body.step,
            "about": body.about,
            "goal": body.goal,
            "journey": body.journey,
        },
    )
    saved = await get_draft(db, user_id=user_id)
    assert saved is not None
    return saved


async def discard(db: AsyncSession, *, user_id: UUID) -> None:
    """The profile is saved, so the lookup's leftovers are no longer needed."""
    await drafts_db.delete_draft(db, user_id=user_id)


async def purge_expired(db: AsyncSession) -> int:
    return await drafts_db.purge_expired(db, now=datetime.now(UTC))
