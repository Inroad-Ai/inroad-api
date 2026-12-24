from __future__ import annotations

from app.journeys.general.schemas import GeneralIntent
from app.journeys.spec import JourneySpec

# No search of its own: agents plans research for it from what the person wants, and
# its first message is the generic one.
SPEC = JourneySpec(
    key="general",
    label="Something else",
    intent_model=GeneralIntent,
    profile_fields=(),
    run_kinds=(),
    pipelines={},
)
