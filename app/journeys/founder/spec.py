from __future__ import annotations

from app.journeys.founder.schemas import FounderIntent
from app.journeys.spec import JourneySpec
from app.outreach_writer.purpose import FOUNDER as PURPOSE

SPEC = JourneySpec(
    key="founder",
    label="Founder",
    intent_model=FounderIntent,
    # A product is not on the person's profile: the founder types it in.
    profile_fields=(),
    run_kinds=("founder_customers", "founder_product_read"),
    pipelines={
        "founder_customers": "find_customers_job",
        "founder_product_read": "read_product_job",
    },
    jobs=(
        "app.pipelines.founder_customers.jobs.find_customers:find_customers_job",
        "app.pipelines.founder_customers.jobs.find_customers:founder_agent_stage_job",
        "app.pipelines.founder_customers.jobs.read_product:read_product_job",
        "app.pipelines.founder_customers.jobs.write_ahead:write_ahead_job",
    ),
    router="app.journeys.founder.routes:router",
    outreach=PURPOSE,
    extra_routers=(
        "app.journeys.founder.outreach_routes:router",
        "app.journeys.founder.routes_search:router",
        "app.journeys.founder.routes_files:router",
    ),
)
