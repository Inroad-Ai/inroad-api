"""Job time limits, shared by the worker settings and the stale-run sweep."""

from __future__ import annotations

from datetime import timedelta

from app.core.llm.chat_completion_provider import MAX_ATTEMPTS, MAX_WAIT_SECONDS
from app.core.settings import settings
from app.services.sourcing_research import COLLECTION_TIMEOUT_SECONDS

# arq's default (300 s) is shorter than one research wait; a job it kills
# leaves the user's stream waiting with no terminal event. Room for two discoveries (the
# second widens the roles),
# the research wait, signals/people collection and the save.
JOB_TIMEOUT_SECONDS = int(
    2 * settings.sourcing_discovery_timeout_seconds
    + settings.sourcing_research_timeout_seconds
    + COLLECTION_TIMEOUT_SECONDS
    + 300
)

# One model call: every attempt at its full timeout plus the longest waits
# between them, and a minute for the reads and the save around it.
OUTREACH_DRAFT_TIMEOUT_SECONDS = int(
    MAX_ATTEMPTS * (settings.llm_timeout_seconds + MAX_WAIT_SECONDS) + 60
)

# The largest accepted document is about 70 sections read four at a time, a
# 90-page one about 16; this leaves room for slow model calls.
CAREER_ARC_PARSE_TIMEOUT_SECONDS = 3600

# The lookup's own source budget plus the reads and writes around it.
ONBOARDING_LOOKUP_JOB_TIMEOUT_SECONDS = int(settings.onboarding_lookup_timeout_seconds + 60)

# The profile page runs the same chain plus the person's GitHub projects.
PROFILE_LOOKUP_JOB_TIMEOUT_SECONDS = int(settings.onboarding_lookup_timeout_seconds * 6 + 60)

# How long a run may stay pending or running before the sweep fails it: its
# job's own limit plus room for a queue backlog.
STALE_RUN_AFTER = {
    "company_match": timedelta(seconds=JOB_TIMEOUT_SECONDS + 600),
    "founder_customers": timedelta(seconds=JOB_TIMEOUT_SECONDS + 600),
    "founder_product_read": timedelta(seconds=JOB_TIMEOUT_SECONDS + 600),
    # A meet people run killed by a restart would block its goal's next search.
    "meet_people_find": timedelta(seconds=JOB_TIMEOUT_SECONDS + 600),
    "job_people_find": timedelta(seconds=JOB_TIMEOUT_SECONDS + 600),
    "outreach_draft": timedelta(seconds=OUTREACH_DRAFT_TIMEOUT_SECONDS + 300),
    "onboarding_lookup": timedelta(seconds=ONBOARDING_LOOKUP_JOB_TIMEOUT_SECONDS + 300),
    "profile_lookup": timedelta(seconds=PROFILE_LOOKUP_JOB_TIMEOUT_SECONDS + 300),
    "career_arc_parse": timedelta(seconds=CAREER_ARC_PARSE_TIMEOUT_SECONDS + 300),
}

# Searches handed to inroad-agents, which starts on one within a minute or two.
# Untouched past this, agents is down or can't call back: say so, don't spin.
AGENTS_PICKUP_LIMIT = timedelta(minutes=4)
AGENTS_SEARCH_KINDS = ("company_match", "founder_customers", "meet_people_find")
