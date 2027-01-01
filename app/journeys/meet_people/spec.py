from __future__ import annotations

from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.journeys.spec import JourneySpec
from app.outreach_writer.purpose import MEET_PEOPLE as PURPOSE

SPEC = JourneySpec(
    key="meet_people",
    label="Meet people",
    intent_model=MeetPeopleIntent,
    profile_fields=(),
    run_kinds=("meet_people_find",),
    pipelines={"meet_people_find": "find_people_job"},
    jobs=(
        "app.pipelines.meet_people.jobs.find_people:find_people_job",
        "app.pipelines.meet_people.jobs.find_people:meet_people_agent_stage_job",
        "app.pipelines.meet_people.jobs.describe_people:describe_people_job",
    ),
    router="app.journeys.meet_people.routes:router",
    outreach=PURPOSE,
    draft_candidates="app.pipelines.meet_people.db.meet_people:draft_candidates",
)
