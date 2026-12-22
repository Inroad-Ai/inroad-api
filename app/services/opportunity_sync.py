"""Keeps inroad-intelligence's copy of opted-in users current and copies its
matches in as notifications (inroad-docs docs/architecture/services/intelligence.md).
Each step commits as it goes, so a failure part-way keeps what was done and
the next run carries on from there."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import notifications as notifications_db
from app.db import opportunity_sync as sync_db
from app.db import profiles as profiles_db
from app.journeys.job_seeker import service as job_seeker_service
from app.models.goal import Goal
from app.models.notification import Notification
from app.models.profile import Profile
from app.pipelines.state import ProfileSnapshot
from app.schemas.intelligence import IntelligenceMatch, IntelligenceProfile
from app.services import match_fit, match_ratings
from app.services.intelligence_client import (
    IntelligenceClient,
    IntelligenceMatchNotFound,
    IntelligenceRejected,
)

logger = logging.getLogger(__name__)

Sessions = Callable[[], AbstractAsyncContextManager[AsyncSession]]

MATCH_FEED = "intelligence:matches"
PAGE_SIZE = 200
MAX_PAGES = 50
FEEDBACK_BATCH = 500
# intelligence's own limits (its schemas/profiles.py); longer items are left
# out rather than failing the whole snapshot.
MAX_TARGET_ROLES, MAX_ROLE_CHARS = 10, 200
MAX_SKILLS, MAX_SKILL_CHARS = 50, 100
MAX_FOLLOWED_DOMAINS = 500


def _strings(values: Any, *, max_items: int, max_chars: int) -> list[str]:
    if not isinstance(values, list):
        return []
    kept = [v.strip() for v in values if isinstance(v, str) and 0 < len(v.strip()) <= max_chars]
    return kept[:max_items]


async def build_profile(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> IntelligenceProfile:
    """The snapshot that crosses to intelligence: roles, skills, location,
    work preference, saved company domains, the years worked (a number
    worked out here; the history itself never crosses) and the countries
    the person left out. Nothing else."""
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    resume = (profile.resume_parsed_json or {}) if profile else {}
    return IntelligenceProfile(
        target_roles=_strings(
            profile.target_roles if profile else [],
            max_items=MAX_TARGET_ROLES,
            max_chars=MAX_ROLE_CHARS,
        ),
        skills=_strings(resume.get("skills"), max_items=MAX_SKILLS, max_chars=MAX_SKILL_CHARS),
        location=((profile.location or "").strip()[:200] or None) if profile else None,
        work_preference=sorted(profile.work_preference) if profile else [],
        followed_domains=await companies_db.followed_domains(
            db, user_id=user_id, limit=MAX_FOLLOWED_DOMAINS, goal_id=goal_id
        ),
        years_experience=_years(resume, profile),
        excluded_countries=sorted(
            match_fit.excluded_countries(profile.excluded_places if profile else [])
        ),
    )


def _years(resume: dict[str, Any], profile: Profile | None) -> float | None:
    history = resume.get("work_history")
    summary = resume.get("summary")
    return match_fit.experience_years(
        ProfileSnapshot(
            work_history=[e for e in history if isinstance(e, dict)]
            if isinstance(history, list)
            else [],
            summary=summary if isinstance(summary, str) else None,
            stated_years=profile.stated_years if profile else None,
            stated_years_at=profile.stated_years_at if profile else None,
        )
    )


def snapshot_hash(profile: IntelligenceProfile) -> str:
    canonical = json.dumps(profile.model_dump(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


async def _goal_for(db: AsyncSession, user_id: UUID) -> Goal | None:
    """The person's job search, or None when they have none (a founder, say) or
    it cannot be read: one user's goals never stop the sync for the others."""
    try:
        return await job_seeker_service.current_default_goal(db, user_id=user_id)
    except AppError:
        return None


async def push_profiles(sessions: Sessions, client: IntelligenceClient) -> dict[str, int]:
    """Sends the snapshots that changed, and deletes intelligence's copy for
    anyone no longer opted in (including deleted accounts: the ledger has no
    foreign key to users)."""
    pushed = removed = rejected = 0
    async with sessions() as db:
        opted_in = await sync_db.all_opted_in_user_ids(db)
        sent = await sync_db.all_snapshot_hashes(db)
        for user_id in sorted(opted_in):
            goal = await _goal_for(db, user_id)
            if goal is None:
                continue
            profile = await build_profile(db, user_id=user_id, goal_id=goal.id)
            digest = snapshot_hash(profile)
            if sent.get(user_id) == digest:
                continue
            try:
                await client.put_profile(user_id, profile)
            except IntelligenceRejected as exc:
                logger.warning(
                    "opportunity profile rejected", extra={"extra_fields": {"reason": str(exc)}}
                )
                rejected += 1
                continue
            await sync_db.save_snapshot(db, user_id=user_id, snapshot_hash=digest)
            await db.commit()
            pushed += 1
        for user_id in sorted(sent.keys() - opted_in):
            await client.delete_profile(user_id)
            await sync_db.forget_snapshot(db, user_id=user_id)
            await db.commit()
            removed += 1
    return {"pushed": pushed, "removed": removed, "rejected": rejected}


def _notification_values(match: IntelligenceMatch, goal_id: UUID) -> dict[str, Any]:
    return {
        "user_id": match.user_id,
        "goal_id": goal_id,
        "match_id": match.match_id,
        "signal_id": match.signal_id,
        "domain": match.domain,
        "kind": match.kind,
        "signal_type": match.signal_type,
        "provider": match.provider,
        "title": match.title,
        "url": match.url,
        "excerpt": match.excerpt,
        "event_start": match.event_start,
        "score": match.score,
        "reasons": match.reasons,
        "intent": match.intent,
        "evidence": [item.model_dump(mode="json") for item in match.evidence],
    }


async def pull_matches(sessions: Sessions, client: IntelligenceClient) -> int:
    """New matches become notifications, only for users still opted in.
    Idempotent per (user, match), so re-reading a page is harmless."""
    added = 0
    async with sessions() as db:
        cursor = await sync_db.get_cursor(db, name=MATCH_FEED)
        opted_in = await sync_db.all_opted_in_user_ids(db)
        goal_ids: dict[UUID, UUID | None] = {}
        for _ in range(MAX_PAGES):
            page = await client.list_matches(cursor=cursor, limit=PAGE_SIZE)
            for match in page.items:
                if match.user_id not in opted_in:
                    continue
                if match.user_id not in goal_ids:
                    goal = await _goal_for(db, match.user_id)
                    goal_ids[match.user_id] = goal.id if goal else None
                goal_id = goal_ids[match.user_id]
                if goal_id is None:
                    continue
                added += await notifications_db.add(db, values=_notification_values(match, goal_id))
            if page.next_cursor and page.next_cursor != cursor:
                cursor = page.next_cursor
                await sync_db.set_cursor(db, name=MATCH_FEED, cursor=cursor)
            await db.commit()
            if len(page.items) < PAGE_SIZE:
                break
    return added


def _actions(row: Notification) -> list[str]:
    return [
        action
        for action, column in notifications_db.ACTION_COLUMNS.items()
        if getattr(row, column.key) is not None
    ]


async def forward_feedback(sessions: Sessions, client: IntelligenceClient) -> int:
    """What users did with their notifications, sent back so a dismissal
    suppresses that company and the rest is kept for learning. Every action
    the row has is sent: intelligence keeps each (match, action) once."""
    forwarded = 0
    async with sessions() as db:
        for row in await notifications_db.all_pending_feedback(db, limit=FEEDBACK_BATCH):
            version = row.feedback_version
            try:
                for action in _actions(row):
                    await client.send_feedback(
                        user_id=row.user_id, match_id=row.match_id, action=action
                    )
            except IntelligenceMatchNotFound:
                pass  # gone there (the user opted out since): nothing left to update
            await notifications_db.mark_feedback_synced(
                db, user_id=row.user_id, notification_id=row.id, version=version
            )
            await db.commit()
            forwarded += 1
    return forwarded


async def sync(sessions: Sessions, client: IntelligenceClient) -> dict[str, int]:
    """Profiles first, so a new opt-in is scored by intelligence's next run;
    then matches; then feedback; then any ratings the per-rating job missed."""
    report = await push_profiles(sessions, client)
    report["notified"] = await pull_matches(sessions, client)
    report["feedback_forwarded"] = await forward_feedback(sessions, client)
    report |= await match_ratings.push_ratings(sessions, client)
    return report
