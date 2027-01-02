"""The tools behind Ask Introlee's "who should I reach out to at X, and how?":
research one company for any of the person's goals, follow that research,
read what it found (with sources) and who to contact, and keep a message
the person approved as a draft in Review. Nothing here sends anything."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.db import people as people_db
from app.db import research_run as research_run_db
from app.goals import service as goals_service
from app.models.company import Company
from app.schemas.agents import (
    BriefFact,
    BriefNews,
    BriefPerson,
    CompanyBrief,
    ResearchProgress,
    ResearchStarted,
)
from app.services import outreach_meet, people_records, research_jobs
from app.utils.domain import normalize_domain

_FACTS, _NEWS, _PEOPLE, _EVENTS = 12, 5, 8, 40
_ALREADY_SENT = AppError(
    "already_contacted",
    "A first message to this person was already sent; write a follow-up from their page.",
    status_code=409,
)


async def start_research(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, domain: str
) -> ResearchStarted:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    clean = normalize_domain(domain)
    ticket = await research_jobs.start(
        get_arq_pool(), user_id=user_id, goal_id=goal_id, domain=clean
    )
    return ResearchStarted(domain=clean, created=ticket.created)


async def research_status(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, domain: str
) -> ResearchProgress:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    clean = normalize_domain(domain)
    pool = get_arq_pool()
    state = await research_jobs.status(pool, user_id=user_id, goal_id=goal_id, domain=clean) or {}
    events: list[dict[str, Any]] = []
    if state.get("request_id"):
        key = research_jobs.events_key(user_id, goal_id, clean, state["request_id"])
        raw = await pool.lrange(key, -_EVENTS, -1)
        events = [json.loads(r.decode() if isinstance(r, bytes) else r) for r in raw]
    return ResearchProgress(domain=clean, status=state.get("status", "none"), events=events)


async def brief(db: AsyncSession, *, user_id: UUID, goal_id: UUID, domain: str) -> CompanyBrief:
    await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    clean = normalize_domain(domain)
    company = await db.scalar(
        select(Company).where(
            Company.user_id == user_id, Company.goal_id == goal_id, Company.domain == clean
        )
    )
    if company is None:
        return CompanyBrief(domain=clean, researched=False)
    runs, _count = await research_run_db.list_research_runs(
        db, user_id=user_id, goal_id=goal_id, company_id=company.id, limit=1
    )
    raw: dict[str, Any] = (runs[0].raw_response or {}) if runs else {}
    people = await people_db.list_people_for_company(
        db, user_id=user_id, goal_id=goal_id, company_id=company.id
    )
    people.sort(key=lambda p: (p.contact_rank is None, p.contact_rank or 0))
    return CompanyBrief(
        domain=clean,
        researched=bool(runs),
        name=company.homepage_title,
        profile=company.profile_json or {},
        facts=[_fact(f) for f in raw.get("facts", []) if _fact(f).text][:_FACTS],
        news=[
            BriefNews(title=n.get("title", ""), link=n.get("link"), published=n.get("published"))
            for n in (raw.get("news") or {}).get("items", [])[:_NEWS]
            if n.get("title")
        ],
        open_roles=company.open_roles,
        people=[
            BriefPerson(
                id=p.id,
                name=p.name,
                title=p.title,
                role=p.role_category,
                pick_rank=p.contact_rank,
                why=p.contact_reason,
                has_email=bool(p.email),
                linkedin_url=p.linkedin_url,
                source_url=p.source_url,
            )
            for p in people[:_PEOPLE]
        ],
    )


def _fact(raw: dict[str, Any]) -> BriefFact:
    value = raw.get("value") or {}
    evidence = raw.get("evidence") or [{}]
    return BriefFact(
        kind=str(raw.get("fact_type") or "fact"),
        text=str(value.get("text") or "") if isinstance(value, dict) else str(value),
        source=evidence[0].get("source_url") if evidence else None,
    )


async def save_draft(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, subject: str, body: str
) -> None:
    """Keeps an approved message as the person's first email draft, in Review."""
    person = await people_records.get_person(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    people_records.ensure_not_paused(person)
    await outreach_meet.ensure_email(db, user_id=user_id, goal_id=goal_id, person=person)
    existing = await outreach_db.list_drafts(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    if any(d.sequence_index == 0 and d.channel == "email" and d.sent_at for d in existing):
        raise _ALREADY_SENT
    await outreach_db.upsert_drafts(
        db,
        user_id=user_id,
        person_id=person_id,
        drafts=[{"channel": "email", "sequence_index": 0, "subject": subject, "body": body}],
        goal_id=goal_id,
    )
