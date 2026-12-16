from __future__ import annotations

from app.journeys.explore.schemas import ExploreIntent
from app.journeys.spec import JourneySpec

# No search yet: the goal only records what the person wants to explore.
SPEC = JourneySpec(
    key="explore",
    label="Explore",
    intent_model=ExploreIntent,
    profile_fields=(),
    run_kinds=(),
    pipelines={},
)
