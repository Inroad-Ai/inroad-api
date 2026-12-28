from __future__ import annotations

from app.journeys.job_seeker.schemas import JobSeekerIntent
from app.journeys.spec import JourneySpec
from app.outreach_writer.purpose import JOB_SEEKER as PURPOSE

SPEC = JourneySpec(
    key="job_seeker",
    label="Job seeker",
    intent_model=JobSeekerIntent,
    profile_fields=tuple(JobSeekerIntent.model_fields),
    run_kinds=("company_match", "outreach_draft", "job_people_find"),
    pipelines={
        "company_match": "match_companies",
        "outreach_draft": "draft_outreach_job",
        "job_people_find": "find_job_people",
    },
    jobs=(
        "app.jobs.match_companies:match_companies",
        "app.jobs.match_companies:job_seeker_agent_stage_job",
        "app.jobs.draft_outreach:draft_outreach_job",
        "app.jobs.find_job_people:find_job_people",
    ),
    router="app.journeys.job_seeker.routes:router",
    default_title="Job search",
    outreach=PURPOSE,
)
