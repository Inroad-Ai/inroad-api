"""The small chip on a people list: whether there is something real to say to this person
and how specific the best of it is, from the same facts the writer is given."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.company import Company
from app.models.person import Person
from app.outreach_evidence import db
from app.outreach_evidence.facts import build_facts
from app.outreach_evidence.schemas import EvidenceStatus, Strength
from app.outreach_evidence.strength import pack_status
from app.pipelines.meet_people.models.meet_people import PersonSource


class EvidenceBadge(BaseModel):
    status: EvidenceStatus
    # The strongest thing that can be said to them; none when nothing can.
    strength: Strength | None = None


def badge_for(
    person: Person, sources: list[PersonSource], company: Company | None
) -> EvidenceBadge:
    facts = build_facts(person, sources, company)
    strongest = max((f.strength for f in facts if f.quotable), default=None)
    return EvidenceBadge(status=pack_status(facts), strength=strongest)


async def badges(
    db_session: AsyncSession, *, user_id: UUID, goal_id: UUID, people: list[Person]
) -> dict[UUID, EvidenceBadge]:
    """A badge for each person: one read of their sources and one of their companies."""
    if not people:
        return {}
    sources = await db.sources_by_person(
        db_session, user_id=user_id, person_ids=[p.id for p in people]
    )
    company_ids = {p.company_id for p in people if p.company_id}
    companies: dict[UUID, Company] = {}
    if company_ids:
        rows = await db_session.scalars(
            select(Company).where(
                Company.user_id == user_id,
                Company.goal_id == goal_id,
                Company.id.in_(company_ids),
            )
        )
        companies = {c.id: c for c in rows}
    return {
        p.id: badge_for(
            p, sources.get(p.id, []), companies.get(p.company_id) if p.company_id else None
        )
        for p in people
    }
