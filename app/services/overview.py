"""Build the Overview action groups from exact, bounded database queries."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import overview as overview_db
from app.models.company import Company
from app.models.person import Person
from app.schemas.company import CompanyOut, OverviewActions
from app.schemas.people import PersonListItem, PersonOut

FOLLOW_UP_AFTER_DAYS = 5


def _people_items(rows: list[tuple[Person, Company]]) -> list[PersonListItem]:
    return [
        PersonListItem(
            **PersonOut.model_validate(person).model_dump(), company_domain=company.domain
        )
        for person, company in rows
    ]


async def get_actions(db: AsyncSession, *, user_id: UUID) -> OverviewActions:
    cutoff = datetime.now(UTC) - timedelta(days=FOLLOW_UP_AFTER_DAYS)
    company_rows, company_total = await overview_db.company_actions(
        db, user_id=user_id, filters=[Company.stage == "contacted", Company.updated_at <= cutoff]
    )
    people_rows, people_total = await overview_db.people_actions(
        db,
        user_id=user_id,
        filters=[Person.stage == "contacted", Person.contacted_at <= cutoff],
    )
    match_ids = await overview_db.latest_match_company_ids(db, user_id=user_id)
    matched_rows, matched_total = await overview_db.company_actions(
        db,
        user_id=user_id,
        filters=[Company.stage == "researched", Company.id.in_(match_ids)],
        newest=True,
    )
    untouched_rows, untouched_total = await overview_db.company_actions(
        db,
        user_id=user_id,
        filters=[
            Company.stage == "researched",
            Company.primary_contact_id.is_not(None),
            Company.contacted_at.is_(None),
            Company.id.not_in(match_ids),
            ~exists(
                select(Person.id).where(
                    Person.user_id == user_id,
                    Person.company_id == Company.id,
                    Person.contacted_at.is_not(None),
                )
            ),
        ],
        newest=True,
    )
    reply_rows, reply_total = await overview_db.people_actions(
        db, user_id=user_id, filters=[Person.stage == "replied"], newest=True
    )
    return OverviewActions(
        follow_up_after_days=FOLLOW_UP_AFTER_DAYS,
        follow_up_companies=[CompanyOut.model_validate(row) for row in company_rows],
        follow_up_companies_total=company_total,
        follow_up_people=_people_items(people_rows),
        follow_up_people_total=people_total,
        new_matches=[CompanyOut.model_validate(row) for row in matched_rows],
        new_matches_total=matched_total,
        never_contacted=[CompanyOut.model_validate(row) for row in untouched_rows],
        never_contacted_total=untouched_total,
        replies=_people_items(reply_rows),
        replies_total=reply_total,
    )
