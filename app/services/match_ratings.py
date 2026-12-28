"""Good fit / not for me on a company or one of its roles. Rating is the
person's consent to learning from it: the Settings page says so, and
resetting forgets every rating here and in inroad-intelligence.

A rating applies at once here (preference_fit's hard rules). Its facts, never
the profile, are sent to intelligence, which learns the patterns; what it
learned is kept in rating_syncs, so reading it never waits on intelligence."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db import match_ratings as ratings_db
from app.db import research_run as research_run_db
from app.journeys.job_seeker import service as job_seeker_service
from app.models.match_rating import MatchRating
from app.schemas.dossier import CompanyDossier, RolePosting
from app.schemas.intelligence import (
    IntelligenceLearned,
    IntelligencePreferences,
    IntelligenceRating,
    IntelligenceRatings,
)
from app.schemas.match_rating import (
    LearnedItem,
    LearningOut,
    RatingIn,
    RatingOut,
    RatingReason,
    RatingVerdict,
)
from app.services import companies as companies_service
from app.services import match_rescore, preference_fit, role_fit
from app.services.intelligence_client import IntelligenceClient, IntelligenceRejected
from app.services.preference_fit import Learned, Taught
from app.utils.countries import country_name

logger = logging.getLogger(__name__)

Sessions = Callable[[], AbstractAsyncContextManager[AsyncSession]]

SYNC_JOB = "sync_ratings"
# A few ratings in a row go in one sync.
SYNC_DELAY = timedelta(seconds=2)
_ROLE_NOT_FOUND = AppError(
    "role_not_found", "That role is no longer in this company's research", status_code=404
)
_FAMILY_LABELS = {
    "frontend": "Frontend",
    "backend": "Backend",
    "fullstack": "Full-stack",
    "mobile": "Mobile",
    "data_analysis": "Data analysis",
    "data_engineering": "Data engineering",
    "ml": "Machine learning",
    "devops": "DevOps and infrastructure",
    "qa": "QA and testing",
    "security": "Security",
    "embedded": "Embedded",
    "design": "Design",
    "product": "Product",
    "sales": "Sales",
    "support": "Support",
}
_WORKPLACE_LABELS = {"onsite": "Onsite", "hybrid": "Hybrid", "remote": "Remote"}
_LEVEL_LABELS = {-1: "Senior and staff roles", 1: "Junior roles"}


async def rate(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, body: RatingIn
) -> RatingOut:
    company = await companies_service.get_company(
        db, user_id=user_id, company_id=company_id, goal_id=goal_id
    )
    values: dict[str, object] = {"verdict": body.verdict.value, "reasons": body.reasons}
    if body.role_key:
        posting = await _posting(
            db, user_id=user_id, company_id=company.id, key=body.role_key, goal_id=goal_id
        )
        facts = preference_fit.facts(role_fit.as_discovered(posting))
        values |= {
            "role_title": posting.title,
            "role_url": posting.url,
            "family": facts.family,
            "skills": list(facts.skills),
            "country": facts.country,
            "workplace": facts.workplace,
            "level": facts.level,
        }
    elif body.verdict is RatingVerdict.down:
        values["reasons"] = [RatingReason.not_this_company]
    row = await ratings_db.upsert(
        db,
        user_id=user_id,
        company_id=company.id,
        role_key=body.role_key,
        values=values,
        goal_id=goal_id,
    )
    await db.commit()
    await request_sync(user_id)
    await match_rescore.request(user_id, goal_id)
    return RatingOut.model_validate(row)


async def withdraw(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, role_key: str
) -> None:
    await ratings_db.remove(
        db, user_id=user_id, company_id=company_id, role_key=role_key, goal_id=goal_id
    )
    await db.commit()
    await request_sync(user_id)
    await match_rescore.request(user_id, goal_id)


async def reset(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> LearningOut:
    """Forgets every rating at once. What intelligence learned stops applying
    now; its copy is cleared by the sync this requests."""
    await ratings_db.remove_all(db, user_id=user_id, goal_id=goal_id)
    if await ratings_db.get_sync(db, user_id=user_id) is not None:
        await ratings_db.save_sync(db, user_id=user_id, ratings_hash="", preferences={})
    await db.commit()
    await request_sync(user_id)
    await match_rescore.request(user_id, goal_id)
    return LearningOut()


async def for_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> list[RatingOut]:
    rows = await ratings_db.for_company(db, user_id=user_id, company_id=company_id, goal_id=goal_id)
    return [RatingOut.model_validate(row) for row in rows]


async def taught(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Taught:
    rows = [rating for rating, _ in await ratings_db.for_user(db, user_id=user_id, goal_id=goal_id)]
    sync = await ratings_db.get_sync(db, user_id=user_id)
    passed_companies = {
        r.company_id
        for r in rows
        if r.verdict == RatingVerdict.down and RatingReason.not_this_company in r.reasons
    }
    return Taught(
        learned=Learned.from_preferences(sync.preferences if sync else None),
        passed_companies=frozenset(passed_companies),
        passed_roles=frozenset(_keys(rows, RatingVerdict.down)),
        liked_roles=frozenset(_keys(rows, RatingVerdict.up)),
    )


async def by_role(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> dict[tuple[UUID, str], RatingOut]:
    """Every role rating the person has, by (company, role key)."""
    rated = await ratings_db.for_user(db, user_id=user_id, goal_id=goal_id)
    return {
        (rating.company_id, rating.role_key): RatingOut.model_validate(rating)
        for rating, _ in rated
        if rating.role_key
    }


def _keys(rows: list[MatchRating], verdict: RatingVerdict) -> set[tuple[UUID, str]]:
    return {(r.company_id, r.role_key) for r in rows if r.role_key and r.verdict == verdict}


async def learning(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> LearningOut:
    rated = await ratings_db.for_user(db, user_id=user_id, goal_id=goal_id)
    sync = await ratings_db.get_sync(db, user_id=user_id)
    learned = IntelligencePreferences.model_validate(sync.preferences if sync else {})
    passed = sorted(
        {
            domain
            for rating, domain in rated
            if not rating.role_key and rating.verdict == RatingVerdict.down
        }
    )
    return LearningOut(
        ratings=len(rated),
        rated_down=sum(1 for rating, _ in rated if rating.verdict == RatingVerdict.down),
        showing_fewer=[
            *_items("skill", learned.avoid_skills, lambda v: f"{v} roles"),
            *_items("family", learned.avoid_families, _family_label),
            *_items("country", learned.avoid_countries, _country_label),
            *_items("workplace", learned.avoid_workplaces, _workplace_label),
            *(
                [LearnedItem(kind="level", label=_LEVEL_LABELS[learned.level_shift])]
                if learned.level_shift in _LEVEL_LABELS
                else []
            ),
            *(LearnedItem(kind="company", label=domain) for domain in passed),
        ],
        showing_more=[
            *_items("family", learned.prefer_families, _family_label),
            *_items("skill", learned.prefer_skills, lambda v: f"{v} roles"),
        ],
        updating=bool(rated) and (sync is None or sync.ratings_hash != _hash(_payload(rated))),
    )


def _items(
    kind: str, learned: list[IntelligenceLearned], label: Callable[[str], str]
) -> list[LearnedItem]:
    return [LearnedItem(kind=kind, label=label(i.value), evidence=i.evidence) for i in learned]


def _family_label(value: str) -> str:
    return f"{_FAMILY_LABELS.get(value, value.replace('_', ' ').capitalize())} roles"


def _country_label(value: str) -> str:
    return f"Roles in {country_name(value) or value}"


def _workplace_label(value: str) -> str:
    return f"{_WORKPLACE_LABELS.get(value, value.capitalize())} roles"


async def _posting(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, key: str
) -> RolePosting:
    raw = await research_run_db.latest_raw_by_company(
        db, user_id=user_id, company_ids=[company_id], goal_id=goal_id
    )
    if company_id not in raw:
        raise _ROLE_NOT_FOUND
    hiring = CompanyDossier.model_validate(raw[company_id]).hiring
    postings = hiring.role_postings if hiring else []
    found = next((p for p in postings if role_fit.role_key(p) == key), None)
    if found is None:
        raise _ROLE_NOT_FOUND
    return found


# --- Sync with inroad-intelligence ---


async def request_sync(user_id: UUID) -> None:
    """Asks the worker to sync this user soon. Best effort: if the queue is
    down, the sync cron sends the same set within ten minutes."""
    try:
        await get_arq_pool().enqueue_job(
            SYNC_JOB, str(user_id), _job_id=f"{SYNC_JOB}:{user_id}", _defer_by=SYNC_DELAY
        )
    except Exception as exc:  # noqa: BLE001 - the rating is saved either way
        logger.warning("rating sync not queued", extra={"extra_fields": {"reason": repr(exc)}})


def _payload(rated: list[tuple[MatchRating, str]]) -> IntelligenceRatings:
    return IntelligenceRatings(
        ratings=[
            IntelligenceRating(
                rating_key=f"{domain}|{rating.role_key}",
                verdict=rating.verdict,
                reasons=list(rating.reasons),
                domain=domain,
                family=rating.family,
                skills=list(rating.skills),
                country=rating.country,
                workplace=rating.workplace,
                level=rating.level,
                rated_at=rating.updated_at,
            )
            for rating, domain in rated
        ]
    )


def _hash(ratings: IntelligenceRatings) -> str:
    canonical = json.dumps(ratings.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


async def push_user(db: AsyncSession, client: IntelligenceClient, *, user_id: UUID) -> bool:
    """Sends the user's ratings when they changed since the last sync and
    keeps what intelligence learned. True when something was sent."""
    goal = await job_seeker_service.find_default_goal(db, user_id=user_id)
    rated = await ratings_db.for_user(db, user_id=user_id, goal_id=goal.id) if goal else []
    sync = await ratings_db.get_sync(db, user_id=user_id)
    ratings = _payload(rated)
    digest = _hash(ratings)
    if (sync is None and not rated) or (sync is not None and sync.ratings_hash == digest):
        return False
    await client.put_ratings(user_id, ratings)
    if rated:
        learned = await client.get_preferences(user_id)
        await ratings_db.save_sync(
            db, user_id=user_id, ratings_hash=digest, preferences=learned.model_dump()
        )
    else:
        await ratings_db.forget_sync(db, user_id=user_id)
    await db.commit()
    return True


async def push_ratings(sessions: Sessions, client: IntelligenceClient) -> dict[str, int]:
    """Every user whose ratings changed, including deleted accounts (their
    rating_syncs row outlives them, so intelligence's copy is cleared)."""
    pushed = rejected = 0
    async with sessions() as db:
        users = await ratings_db.all_rating_user_ids(db) | await ratings_db.all_synced_user_ids(db)
        for user_id in sorted(users):
            try:
                pushed += await push_user(db, client, user_id=user_id)
            except IntelligenceRejected as exc:
                await db.rollback()
                logger.warning("ratings rejected", extra={"extra_fields": {"reason": str(exc)}})
                rejected += 1
    return {"ratings_pushed": pushed, "ratings_rejected": rejected}
