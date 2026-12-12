from __future__ import annotations

from app.journeys.job_seeker.schemas import JobSeekerIntent
from app.journeys.spec import JourneySpec

SPEC = JourneySpec(
    key="job_seeker",
    label="Job seeker",
    intent_model=JobSeekerIntent,
    profile_fields=tuple(JobSeekerIntent.model_fields),
    run_kinds=("company_match",),
    pipelines={"company_match": "match_companies"},
    jobs=("app.jobs.match_companies:match_companies",),
    router="app.journeys.job_seeker.routes:router",
)
