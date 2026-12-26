from __future__ import annotations

from app.journeys.explore.schemas import ExploreIntent
from app.journeys.spec import JourneySpec

# No run yet: the goal records the industry; the pages read our copy of
# what inroad-sourcing published (app/pipelines/industry_explore/).
SPEC = JourneySpec(
    key="explore",
    label="Explore",
    title_from_intent="Explore {industry}",
    intent_model=ExploreIntent,
    profile_fields=(),
    run_kinds=(),
    pipelines={},
    router="app.journeys.explore.routes:router",
)
