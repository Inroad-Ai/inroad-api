from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import companies as companies_db
from app.outreach_evidence import db
from app.outreach_evidence.facts import build_facts
from app.outreach_evidence.schemas import EvidencePack
from app.outreach_evidence.strength import pack_status
from app.services import people_records


async def get_evidence_pack(
    session: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> EvidencePack:
    person = await people_records.get_person(
        session, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    sources = await db.person_sources(session, user_id=user_id, person_id=person.id)
    company = (
        await companies_db.get_company(
            session, user_id=user_id, goal_id=goal_id, company_id=person.company_id
        )
        if person.company_id
        else None
    )
    facts = build_facts(person, sources, company)
    return EvidencePack(person_id=person.id, status=pack_status(facts), facts=facts)
