"""People who nearly made the list: a close match just under the line, or one
more from an organization than we show. A few are kept with the search, and
the user can let one in."""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import send_guard as send_guard_db
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.models.person import Person
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.schemas.meet import Candidate, JustMissed, NearMiss
from app.pipelines.meet_people.schemas.sourcing import SourcingPlan
from app.pipelines.meet_people.services import choosing, common_ground, gates, scoring
from app.pipelines.meet_people.services.common_ground import ProfileFacts
from app.pipelines.meet_people.services.ranking import left_out

KEPT = 5
CLOSE = "A close match, just under the line."
FULL = f"We show at most {gates.MAX_PER_ORG} people from one organization."
_GONE = AppError("just_missed_not_found", "That person is no longer on this list.", status_code=404)


def right_role(person: Candidate, intent: MeetPeopleIntent, plan: SourcingPlan | None) -> bool:
    return scoring.code_checks(person, intent, plan)["role"].result != "no"


def _checked(
    person: Candidate, intent: MeetPeopleIntent, plan: SourcingPlan | None, me: ProfileFacts
) -> Candidate:
    """Someone dropped before scoring gets the checks code can make."""
    if person.fit is None:
        checks = scoring.code_checks(person, intent, plan)
        person.fit, person.fit_breakdown = scoring.fit_from(checks, scoring.criteria(intent, plan))
        person.common_ground = common_ground.from_code(person, me, plan)
    return person


def pick(
    missed: list[NearMiss],
    *,
    kept: list[Candidate],
    intent: MeetPeopleIntent,
    plan: SourcingPlan | None,
    me: ProfileFacts,
) -> list[NearMiss]:
    """At most KEPT, close matches first, then the best of the rest. One who
    made the list after all, in a later round, is not missed."""
    for miss in missed:
        _checked(miss.person, intent, plan, me)
    chosen: list[NearMiss] = []
    for miss in sorted(missed, key=lambda m: (m.reason != CLOSE, -(m.person.fit or 0))):
        seen = [*kept, *(c.person for c in chosen)]
        if not any(gates.same_person(miss.person, other) for other in seen):
            chosen.append(miss)
    return chosen[:KEPT]


def stored(missed: list[NearMiss]) -> list[dict]:
    return [{"id": str(uuid4()), **miss.model_dump(mode="json")} for miss in missed]


async def _still_missed(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person: Candidate
) -> bool:
    """Asked again now: they may be on the list, turned down or blocked since."""
    known = await meet_db.goal_known(db, user_id=user_id, goal_id=goal_id)
    if gates.status_of(known, person) is not None:
        return False
    rules = await choosing.rules(db, user_id=user_id, goal_id=goal_id)
    if left_out(person.title, rules.leave_out_titles):
        return False
    email = (person.email or "").lower()
    domains = {d for d in (person.org_domain, email.rpartition("@")[2]) if d}
    checks = [(email, "")] if email else []
    checks += [("", domain) for domain in domains]
    for address, domain in checks:
        if await send_guard_db.is_blocked(db, user_id=user_id, email=address, domain=domain):
            return False
    return True


async def read(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[JustMissed]:
    """From the newest finished search."""
    result = await meet_db.latest_result(db, user_id=user_id, goal_id=goal_id)
    shown = []
    for item in result.just_missed if result else []:
        miss = NearMiss.model_validate(item)
        person = miss.person
        if not await _still_missed(db, user_id=user_id, goal_id=goal_id, person=person):
            continue
        shown.append(
            JustMissed(
                id=item["id"],
                name=person.name,
                title=person.title,
                org=person.org,
                reason=miss.reason,
                source_url=person.sources[0].url if person.sources else None,
            )
        )
    return shown


async def let_in(db: AsyncSession, *, user_id: UUID, goal_id: UUID, missed_id: UUID) -> Person:
    """Saved like anyone else a search keeps. Asking twice gives the same person."""
    result = await meet_db.latest_result(db, user_id=user_id, goal_id=goal_id)
    items = result.just_missed if result else []
    item = next((i for i in items if i["id"] == str(missed_id)), None)
    if result is None or item is None:
        raise _GONE
    person = NearMiss.model_validate(item).person
    ids = {"user_id": user_id, "goal_id": goal_id}
    if saved := await meet_db.saved_as(db, **ids, person=person):
        return saved
    if not await _still_missed(db, **ids, person=person):
        raise _GONE
    rules = await choosing.rules(db, **ids)
    person.rank = rules.rank_checks(person)
    await meet_db.add_person(db, **ids, run_id=result.run_id, person=person)
    saved = await meet_db.saved_as(db, **ids, person=person)
    assert saved is not None  # just written
    return saved
