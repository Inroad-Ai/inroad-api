from __future__ import annotations

from app.core.errors import AppError
from app.journeys.explore.spec import SPEC as EXPLORE
from app.journeys.founder.spec import SPEC as FOUNDER
from app.journeys.general.spec import SPEC as GENERAL
from app.journeys.job_seeker.spec import SPEC as JOB_SEEKER
from app.journeys.meet_people.spec import SPEC as MEET_PEOPLE
from app.journeys.spec import JourneySpec

JOURNEYS: dict[str, JourneySpec] = {
    JOB_SEEKER.key: JOB_SEEKER,
    FOUNDER.key: FOUNDER,
    EXPLORE.key: EXPLORE,
    MEET_PEOPLE.key: MEET_PEOPLE,
    GENERAL.key: GENERAL,
}


def get_journey(key: str) -> JourneySpec:
    spec = JOURNEYS.get(key)
    if spec is None:
        raise AppError("unknown_journey", f"No journey called {key!r}.", status_code=422)
    return spec


# Run kinds any goal may start. Each is still owned, and its job registered, by
# one journey: an outreach draft is the same work whatever the goal is for.
SHARED_RUN_KINDS = frozenset({"outreach_draft"})


def job_for(journey: str, kind: str) -> str | None:
    """The job that runs `kind` for a goal of `journey`, or None if it can't start there."""
    spec = get_journey(journey)
    if kind in spec.pipelines:
        return spec.pipelines[kind]
    if kind in SHARED_RUN_KINDS:
        return next(s.pipelines[kind] for s in JOURNEYS.values() if kind in s.pipelines)
    return None
