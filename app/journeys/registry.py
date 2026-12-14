from __future__ import annotations

from app.core.errors import AppError
from app.journeys.founder.spec import SPEC as FOUNDER
from app.journeys.job_seeker.spec import SPEC as JOB_SEEKER
from app.journeys.spec import JourneySpec

JOURNEYS: dict[str, JourneySpec] = {
    JOB_SEEKER.key: JOB_SEEKER,
    FOUNDER.key: FOUNDER,
}


def get_journey(key: str) -> JourneySpec:
    spec = JOURNEYS.get(key)
    if spec is None:
        raise AppError("unknown_journey", f"No journey called {key!r}.", status_code=422)
    return spec
