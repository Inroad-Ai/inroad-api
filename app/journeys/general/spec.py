from __future__ import annotations

from app.journeys.general.schemas import GeneralIntent
from app.journeys.spec import JourneySpec

# No search of its own: agents plans a pipeline for it from what the person wants. The
# people part is the meet people search, on a run only agents opens (agent_stage.open_run),
# so there is no run kind to start here. Its first message is the generic one.
SPEC = JourneySpec(
    key="general",
    label="Something else",
    intent_model=GeneralIntent,
    profile_fields=(),
    run_kinds=(),
    pipelines={},
    draft_candidates="app.pipelines.meet_people.db.meet_people:draft_candidates",
    always_ask=True,
)
