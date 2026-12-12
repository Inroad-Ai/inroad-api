from __future__ import annotations

from app.core.errors import AppError
from app.journeys.spec import JourneySpec

JOURNEYS: dict[str, JourneySpec] = {}

# Runs that belong to the user, not to a goal.
USER_RUN_KINDS = frozenset({"career_arc_parse", "onboarding_lookup"})


def get_journey(key: str) -> JourneySpec:
    spec = JOURNEYS.get(key)
    if spec is None:
        raise AppError("unknown_journey", f"No journey called {key!r}.", status_code=422)
    return spec


def goal_run_kinds() -> frozenset[str]:
    return frozenset(kind for spec in JOURNEYS.values() for kind in spec.run_kinds)


def is_known_run_kind(kind: str) -> bool:
    return kind in USER_RUN_KINDS or kind in goal_run_kinds()
