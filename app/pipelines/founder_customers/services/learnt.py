"""What a yes taught, read from saved records only. No model call: the points
are the ones the founder saved from their call notes, and the numbers are
counted from the messages, answers and decisions of the goal."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from statistics import median
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_deals as deals_db
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.schemas.calls import (
    FounderLearnt,
    KindResult,
    LearntPoint,
)
from app.pipelines.meet_people.models.meet_people import Meeting


@dataclass(frozen=True)
class Written:
    """One customer the founder wrote to."""

    kind: str
    first_sent: datetime | None
    answered_at: datetime | None
    said_yes: bool


def by_kind(rows: list[Written]) -> list[KindResult]:
    """Kinds with at least one message, the ones that answer most first."""
    grouped: dict[str, list[Written]] = {}
    for row in rows:
        grouped.setdefault(row.kind, []).append(row)
    results = []
    for kind, items in grouped.items():
        days = [
            max((row.answered_at.date() - row.first_sent.date()).days, 0)
            for row in items
            if row.answered_at and row.first_sent
        ]
        results.append(
            KindResult(
                kind=kind,
                written=len(items),
                answered=sum(row.answered_at is not None or row.said_yes for row in items),
                said_yes=sum(row.said_yes for row in items),
                days_to_answer=round(median(days)) if days else None,
            )
        )
    return sorted(results, key=lambda r: (-r.said_yes, -r.answered / r.written, -r.written, r.kind))


async def _kind_names(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_ids: set[UUID]
) -> dict[tuple[UUID, str], str]:
    names: dict[tuple[UUID, str], str] = {}
    for product_id in product_ids:
        product = await products_db.get_product(
            db, user_id=user_id, goal_id=goal_id, product_id=product_id
        )
        for kind in ((product.intent if product else None) or {}).get("customer_types", []):
            names[(product_id, kind.get("id"))] = kind.get("name")
    return names


async def _written(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[Written]:
    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id)
    drafts = await contacts_db.drafts_by_person(
        db, user_id=user_id, goal_id=goal_id, person_ids=[person.id for _, person, _ in rows]
    )
    won = {
        person_id
        for person_id, _, deal in await deals_db.calls(db, user_id=user_id, goal_id=goal_id)
        if deal is not None and deal.result == "won"
    }
    names = await _kind_names(
        db, user_id=user_id, goal_id=goal_id, product_ids={c.product_id for c, _, _ in rows}
    )
    written = []
    for contact, person, _ in rows:
        sent = sorted(d.sent_at for d in drafts.get(person.id, []) if d.sent_at)
        first = sent[0] if sent else person.contacted_at
        if first is None and person.replied_at is None and person.id not in won:
            continue
        kind_id = contact.customer.get("customer_type", "")
        written.append(
            Written(
                kind=names.get((contact.product_id, kind_id)) or "Other",
                first_sent=first,
                answered_at=person.replied_at,
                said_yes=person.id in won,
            )
        )
    return written


async def learnt(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    why: str,
    meeting: Meeting | None,
) -> FounderLearnt:
    remembered = (meeting.remember if meeting else None) or []
    return FounderLearnt(
        why_chosen=why.strip() or None,
        mattered=[LearntPoint.model_validate(item) for item in remembered],
        kinds=by_kind(await _written(db, user_id=user_id, goal_id=goal_id)),
        has_notes=bool(meeting and meeting.notes),
    )
