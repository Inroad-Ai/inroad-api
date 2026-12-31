"""A saved person as the API returns them, with what is read beside the row:
their sources, unsent draft and meeting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person
from app.outreach_evidence.badge import badge_for
from app.pipelines.meet_people.db import answers as answers_db
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.db import meetings as meetings_db
from app.pipelines.meet_people.models.meet_people import MeetAnswer, PersonSource
from app.pipelines.meet_people.models.meet_people import Meeting as MeetingRow
from app.pipelines.meet_people.schemas.conversations import Answer, Conversation, Meeting, NotNow
from app.pipelines.meet_people.schemas.meet import (
    CommonGround,
    FitCheck,
    MeetPerson,
    MeetSource,
    OpenToTalk,
)
from app.pipelines.meet_people.services import choosing, ranking


@dataclass
class Beside:
    drafts: set[UUID]
    meetings: dict[UUID, MeetingRow]
    rules: choosing.Rules
    sent: dict[UUID, datetime]
    answers: dict[UUID, MeetAnswer]

    def rank(self, person: Person) -> int | None:
        if person.rank_score is not None:
            return person.rank_score
        return self.rules.rank(person)

    def hidden(self, person: Person) -> bool:
        """A job title the user leaves out, on someone they have not acted on."""
        acted = (
            person.stage != meet_db.STARTING_STAGE
            or person.outcome is not None
            or person.not_now_since is not None
            or person.id in self.drafts
            or person.id in self.meetings
        )
        return not acted and ranking.left_out(person.title, self.rules.leave_out_titles)


async def beside(db: AsyncSession, *, user_id: UUID, goal_id: UUID, people: list[Person]) -> Beside:
    ids = [p.id for p in people]
    return Beside(
        drafts=await meetings_db.unsent_email_drafts(db, user_id=user_id, person_ids=ids),
        meetings=await meetings_db.meetings_by_person(db, user_id=user_id, person_ids=ids),
        rules=await choosing.rules(db, user_id=user_id, goal_id=goal_id),
        sent=await meetings_db.first_sends(db, user_id=user_id, person_ids=ids),
        answers=await answers_db.answers_by_person(db, user_id=user_id, person_ids=ids),
    )


def listed(person: Person, extra: Beside) -> bool:
    """Still on the user's list: not turned down, closed or left out."""
    return (
        person.outcome != "wrong_person" and person.stage != "closed" and not extra.hidden(person)
    )


def order(rank: int | None, fit: int | None, name: str) -> tuple[int, int, str]:
    """By rank, then fit, then name; unscored people last."""
    return (-(rank if rank is not None else -1), -(fit if fit is not None else -1), name)


def conversation(person: Person, meeting: MeetingRow | None, has_draft: bool) -> Conversation:
    """Where things stand with this person. Derived, never stored."""
    if meeting is not None:
        return "met" if meeting.status == "done" else "call_booked"
    if person.stage == "replied":
        return "answered"
    if person.stage == "contacted":
        return "sent"
    return "written" if has_draft else "none"


def person_view(
    person: Person, sources: list[PersonSource], extra: Beside, *, is_new: bool = False
) -> MeetPerson:
    links = person.links or {}
    meeting = extra.meetings.get(person.id)
    has_draft = person.id in extra.drafts
    return MeetPerson(
        id=person.id,
        name=person.name,
        title=person.title,
        org=person.org_name,
        org_domain=person.org_domain,
        place=person.location,
        industry=person.industry,
        described_at=person.described_at,
        links=links,
        found_by=person.found_by or [],
        fit=person.fit_score,
        why=person.why,
        fit_breakdown=[FitCheck.model_validate(c) for c in person.fit_breakdown or []],
        email=person.email,
        email_status=person.email_status,
        email_provider=person.email_provider,
        email_checked_at=person.email_checked_at,
        stage=person.stage,
        outcome=person.outcome,
        is_new=is_new,
        sources=[MeetSource.model_validate(s) for s in sources],
        evidence=badge_for(person, sources, None),
        common_ground=[CommonGround.model_validate(c) for c in person.common_ground or []],
        open_to_talk=OpenToTalk.model_validate(person.open_to_talk)
        if person.open_to_talk
        else None,
        contact_url=links.get("contact"),
        has_draft=has_draft,
        rank=extra.rank(person),
        meeting=Meeting.model_validate(meeting) if meeting else None,
        conversation=conversation(person, meeting, has_draft),
        found_at=person.first_found_at,
        contacted_at=person.contacted_at or extra.sent.get(person.id),
        answered_at=person.replied_at,
        answer=Answer.model_validate(extra.answers[person.id])
        if person.id in extra.answers
        else None,
        not_now=NotNow(since=person.not_now_since, ask_again_on=person.not_now_until)
        if person.not_now_since
        else None,
    )
