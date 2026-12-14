from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import outreach as outreach_db
from app.db import today_item_states as states_db
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.today_item_state import TodayItemState
from app.schemas.company import CompanySort, CompanyStage, NextStep
from app.schemas.today import TodayDraft, TodayItem, TodayKind, TodayQueue, TodayRole
from app.services import match_ratings as match_ratings_service
from app.services import overview_insights

FOLLOW_UP_AFTER = timedelta(days=7)
MAX_ITEMS = 20
# Companies read per stage. Reach-out is the long tail, so it reads fewer.
_PER_STAGE = 30
_REACH_OUT_READ = 15
_KIND_ORDER = {
    TodayKind.reply: 0,
    TodayKind.interview: 1,
    TodayKind.follow_up: 2,
    TodayKind.reach_out: 3,
}
_NOT_FOUND = AppError("company_not_found", "Company not found", status_code=404)


@dataclass
class _Candidate:
    company: Company
    kind: TodayKind
    reason: str
    since: datetime
    last_contact: datetime | None = None


async def queue(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> TodayQueue:
    now = datetime.now(UTC)
    taught = await match_ratings_service.taught(db, user_id=user_id, goal_id=goal_id)
    by_stage: dict[CompanyStage, list[Company]] = {}
    for stage, size in (
        (CompanyStage.responded, _PER_STAGE),
        (CompanyStage.interviewing, _PER_STAGE),
        (CompanyStage.contacted, _PER_STAGE),
        (CompanyStage.researched, _REACH_OUT_READ),
    ):
        rows, _ = await companies_db.list_companies(
            db,
            user_id=user_id,
            search=None,
            stage=stage.value,
            sort=CompanySort.updated_desc
            if stage != CompanyStage.contacted
            else CompanySort.updated_asc,
            page=1,
            page_size=size,
            goal_id=goal_id,
        )
        by_stage[stage] = [row for row in rows if not taught.passed_on(row.id)]

    contacted = by_stage[CompanyStage.contacted]
    sent = await outreach_db.last_sent_by_company(
        db, user_id=user_id, company_ids=[company.id for company in contacted], goal_id=goal_id
    )
    candidates = _candidates(by_stage, sent, now)

    states = await states_db.list_for_user(db, user_id=user_id, goal_id=goal_id)
    visible: list[_Candidate] = []
    snoozed = 0
    for candidate in candidates:
        state = states.get((candidate.company.id, candidate.kind.value))
        if _is_snoozed(state, now):
            snoozed += 1
        elif not _is_done(state, candidate):
            visible.append(candidate)

    companies = [candidate.company for candidate in visible]
    steps = await overview_insights.steps_by_company(
        db, user_id=user_id, companies=companies, goal_id=goal_id
    )
    visible = [
        candidate
        for candidate in visible
        if candidate.kind != TodayKind.reach_out
        or steps[candidate.company.id].match_score is not None
    ]
    visible.sort(key=lambda candidate: _rank(candidate, steps[candidate.company.id]))
    visible = visible[:MAX_ITEMS]

    person_ids = [
        step.contact.person_id
        for candidate in visible
        if (step := steps[candidate.company.id]).contact is not None
    ]
    drafts = await outreach_db.next_unsent_by_person(
        db, user_id=user_id, person_ids=person_ids, goal_id=goal_id
    )
    items = [_item(candidate, steps[candidate.company.id], drafts, now) for candidate in visible]
    return TodayQueue(items=items, snoozed=snoozed)


def _candidates(
    by_stage: dict[CompanyStage, list[Company]], sent: dict[UUID, datetime], now: datetime
) -> list[_Candidate]:
    found: list[_Candidate] = []
    for company in by_stage[CompanyStage.responded]:
        found.append(_Candidate(company, TodayKind.reply, "They replied", company.updated_at))
    for company in by_stage[CompanyStage.interviewing]:
        found.append(
            _Candidate(company, TodayKind.interview, "You are interviewing", company.updated_at)
        )
    for company in by_stage[CompanyStage.contacted]:
        last = sent.get(company.id) or company.contacted_at or company.updated_at
        if now - last >= FOLLOW_UP_AFTER:
            days = (now - last).days
            found.append(
                _Candidate(company, TodayKind.follow_up, f"No reply in {days} days", last, last)
            )
    for company in by_stage[CompanyStage.researched]:
        found.append(
            _Candidate(
                company,
                TodayKind.reach_out,
                "A good fit you have not written to",
                company.created_at,
            )
        )
    return found


def _is_snoozed(state: TodayItemState | None, now: datetime) -> bool:
    return state is not None and state.snoozed_until is not None and state.snoozed_until > now


def _is_done(state: TodayItemState | None, candidate: _Candidate) -> bool:
    """A follow-up comes back once a newer message makes it quiet again; the
    other kinds stay done until the company's stage changes (which clears the
    state)."""
    if state is None or state.done_at is None:
        return False
    if candidate.kind == TodayKind.follow_up:
        return state.done_at >= candidate.since
    return True


def _rank(candidate: _Candidate, step: NextStep) -> tuple[int, float, int]:
    """Kind first; then the longest wait for follow-ups, the best match for
    the rest."""
    wait = candidate.since.timestamp() if candidate.kind == TodayKind.follow_up else 0.0
    return (_KIND_ORDER[candidate.kind], wait, -(step.match_score or 0))


def _item(
    candidate: _Candidate, step: NextStep, drafts: dict[UUID, OutreachDraft], now: datetime
) -> TodayItem:
    company = candidate.company
    draft = drafts.get(step.contact.person_id) if step.contact else None
    return TodayItem(
        id=f"{candidate.kind.value}:{company.id}",
        kind=candidate.kind,
        company_id=company.id,
        domain=company.domain,
        homepage_title=company.homepage_title,
        logo_url=company.logo_url,
        stage=company.stage,
        reason=candidate.reason,
        since=candidate.since,
        last_contact_at=candidate.last_contact,
        days_since_contact=(now - candidate.last_contact).days if candidate.last_contact else None,
        role=(
            TodayRole(
                title=step.role_title,
                url=step.role_url,
                fit_reason=step.fit_reason,
                match_score=step.match_score,
                match_band=step.match_band,
            )
            if step.role_title
            else None
        ),
        contact=step.contact,
        draft=(
            TodayDraft(
                person_id=draft.person_id,
                channel=draft.channel,
                sequence_index=draft.sequence_index,
                subject=draft.subject,
                body=draft.body,
            )
            if draft is not None
            else None
        ),
    )


async def snooze(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, kind: TodayKind, days: int
) -> None:
    await _require_company(db, user_id=user_id, company_id=company_id, goal_id=goal_id)
    until = datetime.now(UTC) + timedelta(days=days)
    await states_db.snooze(
        db, user_id=user_id, company_id=company_id, kind=kind.value, until=until, goal_id=goal_id
    )


async def done(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, kind: TodayKind
) -> None:
    await _require_company(db, user_id=user_id, company_id=company_id, goal_id=goal_id)
    await states_db.mark_done(
        db, user_id=user_id, company_id=company_id, kind=kind.value, goal_id=goal_id
    )


async def undo(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, kind: TodayKind
) -> None:
    await states_db.clear(
        db, user_id=user_id, company_id=company_id, kind=kind.value, goal_id=goal_id
    )


async def _require_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> None:
    if (
        await companies_db.get_company(db, user_id=user_id, company_id=company_id, goal_id=goal_id)
        is None
    ):
        raise _NOT_FOUND
