"""Who a running search has found so far, kept in Redis so the run read can
show them before scoring. Public details only, read after a user-scoped run
lookup."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.meet_people.schemas.meet import Candidate, MeetPreviewPerson
from app.pipelines.meet_people.schemas.sourcing import SourcingFoundPerson, SourcingPlan
from app.pipelines.meet_people.services import common_ground, gates, people_search, scoring
from app.pipelines.meet_people.services.common_ground import ProfileFacts
from app.pipelines.meet_people.services.gates import Known
from app.pipelines.meet_people.services.ranking import left_out

logger = logging.getLogger(__name__)

KEY = "meet-people:preview:{}"
TTL_SECONDS = 2 * 60 * 60


def _hidden(person: Candidate, known: list[Known], titles: list[str]) -> bool:
    """Whom the checks after the search drop by what is already known here."""
    status = gates.status_of(known, person)
    if status in ("dismissed", "contacted"):
        return True
    return status is None and left_out(person.title, titles)


def build(
    kept: list[Candidate],
    found: list[SourcingFoundPerson],
    *,
    intent: MeetPeopleIntent | None = None,
    plan: SourcingPlan | None = None,
    me: ProfileFacts | None = None,
    known: list[Known] | None = None,
    leave_out_titles: list[str] | None = None,
) -> list[MeetPreviewPerson]:
    """People kept in earlier rounds and this round's, each name once. With an
    `intent` each gets a first score from code, no model call, best first."""
    seen: set[str] = set()
    named: list[Candidate] = []
    for person in [*kept, *people_search.as_candidates(found)]:
        key = person.name.casefold()
        if key in seen or _hidden(person, known or [], leave_out_titles or []):
            continue
        seen.add(key)
        named.append(person)
    return first_scores(named, intent=intent, plan=plan, me=me)


def first_scores(
    people: list[Candidate],
    *,
    intent: MeetPeopleIntent | None = None,
    plan: SourcingPlan | None = None,
    me: ProfileFacts | None = None,
) -> list[MeetPreviewPerson]:
    """People the model has not checked yet, with a score from code alone."""
    shown: list[MeetPreviewPerson] = []
    for person in people:
        shared = common_ground.from_code(person, me, plan) if me else []
        shown.append(
            MeetPreviewPerson(
                name=person.name,
                title=person.title,
                org=person.org,
                place=person.place,
                source_url=person.sources[0].url if person.sources else None,
                fit=scoring.code_fit(person, intent, plan) if intent else None,
                shared=shared[0].text if shared else None,
                open_to_talk=person.open_to_talk is not None,
            )
        )
    return sorted(shown, key=lambda p: -(p.fit or 0))


def checked(people: list[Candidate]) -> list[MeetPreviewPerson]:
    """Whom the full check kept, in the order given, while the others are checked and
    emails are looked up."""
    return [
        MeetPreviewPerson(
            name=person.name,
            title=person.title,
            org=person.org,
            place=person.place,
            source_url=person.sources[0].url if person.sources else None,
            fit=person.fit,
            shared=person.common_ground[0].text if person.common_ground else None,
            open_to_talk=person.open_to_talk is not None,
            checked=True,
        )
        for person in people
    ]


async def store(redis: Any, run_id: UUID, people: list[MeetPreviewPerson]) -> None:
    """The latest list replaces the last one. Never fails the run."""
    if redis is None or not people:
        return
    try:
        body = json.dumps([p.model_dump() for p in people])
        await redis.set(KEY.format(run_id), body, ex=TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - a preview, the run goes on
        logger.warning("meet people preview not stored: %s", type(exc).__name__)


async def read(redis: Any, run_id: UUID) -> list[MeetPreviewPerson]:
    """An empty list when Redis has nothing or cannot be read."""
    try:
        raw = await redis.get(KEY.format(run_id))
        if raw is None:
            return []
        rows = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        return [MeetPreviewPerson.model_validate(r) for r in rows]
    except Exception as exc:  # noqa: BLE001 - the run reads without its preview
        logger.warning("meet people preview unreadable: %s", type(exc).__name__)
        return []
