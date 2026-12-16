from __future__ import annotations

from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.journeys.spec import JourneySpec

# No search yet: the goal only records who the person wants to meet.
SPEC = JourneySpec(
    key="meet_people",
    label="Meet people",
    intent_model=MeetPeopleIntent,
    profile_fields=(),
    run_kinds=(),
    pipelines={},
)
