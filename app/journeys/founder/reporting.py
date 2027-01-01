"""Gathers a founder goal's rows for the History page, the Reports page and the
website checks. The counting is in pipelines/founder_customers/services."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import enforce
from app.core.rate_limit_policies import FOUNDER_SITE_CHECK_PER_USER
from app.db import pipeline_run as pipeline_run_db
from app.journeys.founder import service
from app.journeys.founder.schemas import FounderIntent
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_deals as deals_db
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.db import founder_results as results_db
from app.pipelines.founder_customers.schemas.fit import CheckResult
from app.pipelines.founder_customers.schemas.founder import FounderResultBody
from app.pipelines.founder_customers.schemas.reports import (
    FounderHistory,
    FounderReport,
    SiteCheck,
)
from app.pipelines.founder_customers.services import (
    fit,
    founder_runs,
    history,
    report,
    search_ask,
    search_history,
    site_check,
)

_CHECKS = TypeAdapter(list[CheckResult])
_RUN_LIMIT = 200
_CACHE_SECONDS = 3600
_CACHE_SIZE = 500
# Website checks by (user, product, website, last site read), so reading the
# site again checks it again.
_checks: dict[tuple[str, ...], tuple[float, SiteCheck]] = {}


@dataclass(frozen=True)
class _Goal:
    intents: dict[str, FounderIntent]
    contacts: list[history.ContactRow]
    search_runs: list[PipelineRun]
    results: dict[UUID, FounderResultBody]

    def product_name(self, subject: str) -> str:
        intent = self.intents.get(subject)
        return intent.product.name if intent and intent.product else "a removed product"


def _reason(customer: dict[str, Any]) -> str | None:
    try:
        return fit.main_reason(_CHECKS.validate_python(customer.get("checks") or []))
    except ValidationError:  # saved before checks had this shape
        return None


async def _contacts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, intents: dict[str, FounderIntent]
) -> list[history.ContactRow]:
    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id)
    drafts = await contacts_db.drafts_by_person(
        db, user_id=user_id, goal_id=goal_id, person_ids=[person.id for _, person, _ in rows]
    )
    calls = {
        person_id: (meeting, deal)
        for person_id, meeting, deal in await deals_db.calls(db, user_id=user_id, goal_id=goal_id)
    }
    kinds = {
        (product_id, kind.id): kind.name
        for product_id, intent in intents.items()
        for kind in intent.customer_types
    }
    found = []
    for contact, person, _ in rows:
        meeting, deal = calls.get(person.id, (None, None))
        kind = str(contact.customer.get("customer_type") or "")
        found.append(
            history.ContactRow(
                person_id=str(person.id),
                person=person.name,
                company=str(contact.customer.get("name") or person.name),
                kind=kinds.get((str(contact.product_id), kind), "Other"),
                added_at=contact.created_at,
                contacted_at=person.contacted_at,
                replied_at=person.replied_at,
                drafts=[
                    history.DraftRow(
                        id=str(d.id),
                        channel=d.channel,
                        first=d.sequence_index == 0,
                        created_at=d.created_at,
                        sent_at=d.sent_at,
                    )
                    for d in drafts.get(person.id, [])
                ],
                call=history.CallRow(
                    booked_at=meeting.created_at,
                    starts_at=meeting.starts_at,
                    done=meeting.status == "done",
                    minutes=meeting.duration_minutes,
                )
                if meeting
                else None,
                deal=history.DealRow(
                    result=deal.result, decided_at=deal.decided_at, agreed=deal.agreed
                )
                if deal
                else None,
                reason=_reason(contact.customer),
            )
        )
    return found


async def _load(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> _Goal:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    products = await products_db.list_products(db, user_id=user_id, goal_id=goal_id)
    intents = {str(p.id): FounderIntent.model_validate(p.intent) for p in products}
    runs = await pipeline_run_db.list_runs(
        db, user_id=user_id, goal_id=goal_id, kind=founder_runs.KIND, limit=_RUN_LIMIT
    )
    stored = await results_db.get_founder_results(
        db, user_id=user_id, pipeline_run_ids=[r.id for r in runs]
    )
    return _Goal(
        intents=intents,
        contacts=await _contacts(db, user_id=user_id, goal_id=goal_id, intents=intents),
        search_runs=runs,
        results={k: FounderResultBody.model_validate(v) for k, v in stored.items()},
    )


def _search_row(goal: _Goal, run: PipelineRun) -> history.SearchRow:
    result = goal.results.get(run.id) or FounderResultBody()
    ask = search_ask.stored(run.params)
    return history.SearchRow(
        id=str(run.id),
        product=goal.product_name(run.subject),
        status=run.status,
        started_at=run.started_at or run.created_at,
        finished_at=run.finished_at,
        companies=len(result.decided()),
        competitors=len(result.competitors),
        investors=len(result.investors),
        task=ask.task,
        asked=len(ask.check),
    )


async def read_history(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderHistory:
    goal = await _load(db, user_id=user_id, goal_id=goal_id)
    reads = await pipeline_run_db.list_runs(
        db, user_id=user_id, goal_id=goal_id, kind="founder_product_read", limit=_RUN_LIMIT
    )
    return FounderHistory(
        events=history.build(
            searches=[_search_row(goal, run) for run in goal.search_runs],
            reads=[
                history.SiteReadRow(
                    id=str(r.id),
                    status=r.status,
                    started_at=r.started_at or r.created_at,
                    finished_at=r.finished_at,
                )
                for r in reads
            ],
            contacts=goal.contacts,
            now=datetime.now(UTC),
        )
    )


async def read_report(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderReport:
    goal = await _load(db, user_id=user_id, goal_id=goal_id)
    # Newest first, as combine() expects; a company found twice counts once.
    finished = sorted(
        (
            search_history.of_run(r, goal.results[r.id])
            for r in goal.search_runs
            if r.status == "completed" and r.id in goal.results and r.subject in goal.intents
        ),
        key=lambda s: s.finished_at or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    left = [item for intent in goal.intents.values() for item in intent.not_a_fit]
    gone = {item.name.casefold() for item in left}
    return report.build(
        contacts=goal.contacts,
        found_at=[
            c.found_at
            for c in search_history.combine(finished).customers
            if c.checked and c.name.casefold() not in gone
        ],
        left_out=[item.reason for item in left],
        now=datetime.now(UTC),
    )


async def check_site(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> SiteCheck:
    product = await service.get_product(db, user_id=user_id, goal_id=goal_id, product_id=product_id)
    intent = FounderIntent.model_validate(product.intent)
    read = await pipeline_run_db.get_latest_run(
        db, user_id=user_id, goal_id=goal_id, kind="founder_product_read", subject=str(product_id)
    )
    website = str(intent.product.website) if intent.product and intent.product.website else None
    if website is None and read is not None:
        website = (read.params or {}).get("website")
    if not website:
        return SiteCheck(status="no_site")
    key = (str(user_id), str(product_id), website, str(read.id) if read else "")
    cached = _checks.get(key)
    if cached and time.monotonic() - cached[0] < _CACHE_SECONDS:
        return cached[1]
    # Counted only when the site is really fetched.
    await enforce(FOUNDER_SITE_CHECK_PER_USER, str(user_id))
    # No database work while the site is fetched.
    await db.commit()
    found = await site_check.check(website)
    if found.status == "done":
        if len(_checks) >= _CACHE_SIZE:
            _checks.pop(next(iter(_checks)))
        _checks[key] = (time.monotonic(), found)
    return found
