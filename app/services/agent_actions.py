"""Changes a person approved in Ask, each done by the service the app's own button uses.
What a journey's screens cannot do, Ask cannot do there either."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.goals import service as goals_service
from app.journeys.founder import service as founder_service
from app.journeys.founder.schemas import NotAFitIn
from app.journeys.job_seeker.service import JOURNEY as JOB_SEEKER
from app.journeys.meet_people.service import JOURNEY as MEET_PEOPLE
from app.pipelines.meet_people.services import not_now
from app.schemas import agent_workspace as actions
from app.schemas.match_rating import RatingIn
from app.schemas.send_guard import DoNotContactIn
from app.services import companies as companies_service
from app.services import match_ratings, outreach_queue, people_records, person_outcomes, send_guard
from app.services import today as today_service

_NOT_FOR_THIS_GOAL = AppError(
    "not_for_this_goal", "This kind of goal does not have that.", status_code=409
)
_NOTE_FULL = AppError("note_full", "The notes on this company are full.", status_code=409)
# Room for years of short notes; Ask adds to them and never replaces them.
_MAX_NOTES = 5000


async def carry_out(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, action: actions.WorkspaceAction
) -> int:
    """How many things changed. Companies and people are checked to be this goal's before
    the first change, so an unknown one changes none."""
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    who = {"user_id": user_id, "goal_id": goal_id}

    def only_for(journey: str) -> None:
        if goal.journey != journey:
            raise _NOT_FOR_THIS_GOAL

    async def own_companies(ids: Iterable[UUID]) -> list[UUID]:
        only_for(JOB_SEEKER)
        return [
            (await companies_service.get_company(db, **who, company_id=i)).id
            for i in dict.fromkeys(ids)
        ]

    async def own_people(ids: Iterable[UUID]) -> list[UUID]:
        return [
            (await people_records.get_person(db, **who, person_id=i)).id for i in dict.fromkeys(ids)
        ]

    match action:
        case actions.MoveCompanies():
            ids = await own_companies(action.company_ids)
            for i in ids:
                await companies_service.update_stage(
                    db, **who, company_id=i, new_stage=action.stage
                )
            return len(ids)
        case actions.RateCompanies():
            ids = await own_companies(action.company_ids)
            for i in ids:
                if action.verdict is None:
                    await match_ratings.withdraw(db, **who, company_id=i, role_key="")
                else:
                    await match_ratings.rate(
                        db, **who, company_id=i, body=RatingIn(verdict=action.verdict)
                    )
            return len(ids)
        case actions.NoteCompany():
            only_for(JOB_SEEKER)
            company = await companies_service.get_company(db, **who, company_id=action.company_id)
            notes = "\n".join(n for n in (company.notes, action.note.strip()) if n)
            if len(notes) > _MAX_NOTES:
                raise _NOTE_FULL
            await companies_service.update_notes(db, **who, company_id=company.id, notes=notes)
            return 1
        case actions.MovePeople():
            ids = await own_people(action.person_ids)
            for i in ids:
                await people_records.update_person_stage(
                    db, **who, person_id=i, new_stage=action.stage
                )
            return len(ids)
        case actions.PersonOutcomes():
            ids = await own_people(action.person_ids)
            for i in ids:
                await person_outcomes.set_outcome(db, **who, person_id=i, outcome=action.outcome)
            return len(ids)
        case actions.NotNow():
            only_for(MEET_PEOPLE)
            for i in (ids := await own_people(action.person_ids)):
                person = await people_records.get_person(db, **who, person_id=i)
                if action.undo:
                    await not_now.resume(db, person=person)
                else:
                    await not_now.pause(db, person=person, ask_again_on=action.ask_again_on)
            return len(ids)
        case actions.LeaveOutCustomers():
            only_for("founder")
            for name in action.names:
                if action.undo:
                    await founder_service.put_back(
                        db, **who, product_id=action.product_id, name=name
                    )
                else:
                    await founder_service.mark_not_a_fit(
                        db,
                        **who,
                        product_id=action.product_id,
                        body=NotAFitIn(name=name, reason=action.reason),
                    )
            return len(action.names)
        case actions.TodayAction():
            await own_companies(item.company_id for item in action.items)
            for item in action.items:
                ref = {**who, "company_id": item.company_id, "kind": item.kind}
                if action.undo:
                    await today_service.undo(db, **ref)
                elif action.snooze_days:
                    await today_service.snooze(db, **ref, days=action.snooze_days)
                else:
                    await today_service.done(db, **ref)
            return len(action.items)
        case actions.Block():
            entry = DoNotContactIn(kind=action.kind, value=action.value)
            if action.do == "block":
                await send_guard.add_blocked(db, user_id=user_id, body=entry)
            else:
                await send_guard.remove_blocked_value(db, user_id=user_id, body=entry)
            return 1
        case actions.CancelEmails():
            for draft_id in action.draft_ids:
                await outreach_queue.cancel(db, user_id=user_id, draft_id=draft_id)
            return len(action.draft_ids)
