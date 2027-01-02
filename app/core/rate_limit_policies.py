"""Every request limit in one place. Per-IP limits stop one machine from
hammering an endpoint; per-email limits stop many machines from targeting
one account or inbox; per-user limits cap paid work (LLM, Olostep, Hunter)."""

from __future__ import annotations

from app.core.rate_limit import RateLimit
from app.core.settings import settings

_MINUTE = 60
_HOUR = 60 * _MINUTE

# Auth, keyed by client IP.
SIGNUP_PER_IP = RateLimit("signup:ip", limit=5, window_seconds=_HOUR)
LOGIN_PER_IP = RateLimit("login:ip", limit=20, window_seconds=15 * _MINUTE)
AUTH_EMAIL_PER_IP = RateLimit("auth-email:ip", limit=10, window_seconds=_HOUR)
AUTH_TOKEN_PER_IP = RateLimit("auth-token:ip", limit=20, window_seconds=15 * _MINUTE)

# Auth, keyed by the email address in the request body.
LOGIN_PER_EMAIL = RateLimit("login:email", limit=10, window_seconds=15 * _MINUTE)
# Each request sends a real email: low, so nobody can flood an inbox.
AUTH_EMAIL_PER_EMAIL = RateLimit("auth-email:email", limit=3, window_seconds=_HOUR)

# Every signed-in request that changes something (core/auth.py). One a second,
# so only a script reaches it; routes that cost money have lower limits below.
WRITE_PER_USER = RateLimit("write:user", limit=3600, window_seconds=_HOUR)

# Signed-in, keyed by user.
CHANGE_PASSWORD_PER_USER = RateLimit("change-password:user", limit=5, window_seconds=15 * _MINUTE)
# Checks a password, so it is limited like changing one.
DELETE_ACCOUNT_PER_USER = RateLimit("delete-account:user", limit=5, window_seconds=15 * _MINUTE)
# Reads everything someone has, so it is not something to repeat quickly.
DATA_EXPORT_PER_USER = RateLimit("data-export:user", limit=5, window_seconds=_HOUR)

# Opening a checkout or the billing page: one call to Polar each.
CHECKOUT_PER_USER = RateLimit("checkout:user", limit=20, window_seconds=_HOUR)

# Paid work, keyed by user. Sized well above what one person does by hand in
# the app, so only scripted use hits them.
# Research and match also draw on sourcing's shared hourly quota (30 research
# runs, 100 discovery runs for the whole service), so these two are sized so
# one person cannot use it all: 10 research runs is a third of it, and 5 scans
# are at most 10 discovery runs, a tenth (a scan that finds nothing searches a
# second time with related roles).
RESEARCH_PER_USER = RateLimit("research:user", limit=10, window_seconds=_HOUR)
# With billing on, free uses and credits are the real cap: nobody who just paid should wait.
MATCH_PER_USER = RateLimit(
    "match:user",
    limit=settings.billing_searches_per_hour if settings.billing_enabled else 5,
    window_seconds=_HOUR,
)
# Model work nobody pays credits for (briefs, industry reports, planning a project) keeps the
# old limit. With billing off it shares one count with the searches, as it always has.
UNPAID_WORK_PER_USER = RateLimit(
    "unpaid-work:user" if settings.billing_enabled else "match:user",
    limit=5,
    window_seconds=_HOUR,
)
# Ask Introlee turns: each can spend model calls and sourcing searches.
ASK_PER_USER = RateLimit("ask:user", limit=60, window_seconds=_HOUR)
# Reading a picture or a scan is a model call.
ASK_FILE_PER_USER = RateLimit("ask-file:user", limit=30, window_seconds=_HOUR)
# Files read, counted only when one is read; the hourly limit above covers the rest.
ASK_FILE_READ_PER_USER = RateLimit(
    "ask-file-read:user",
    limit=10,
    window_seconds=6 * _HOUR,
    reason="You can attach 10 files every 6 hours.",
)
# The Explore question box: a word match now, one model call later (LLD step 10).
EXPLORE_ASK_PER_USER = RateLimit("explore-ask:user", limit=30, window_seconds=_HOUR)
# Asking for an industry. The web asks again every 4 seconds while one builds
# (900 an hour), so the route limit only stops scripted use; each call that
# reaches sourcing can cost a model call there and has its own lower limit.
EXPLORE_INDUSTRY_ASK_PER_USER = RateLimit(
    "explore-industry-ask:user", limit=1800, window_seconds=_HOUR
)
EXPLORE_INDUSTRY_REQUEST_PER_USER = RateLimit(
    "explore-industry-request:user", limit=20, window_seconds=_HOUR
)
# Reading the opening sentence costs one model call, so it is capped per user.
EXPLORE_SENTENCE_PER_USER = RateLimit("explore-sentence:user", limit=30, window_seconds=_HOUR)
OUTREACH_DRAFT_PER_USER = RateLimit("outreach-draft:user", limit=40, window_seconds=_HOUR)
RESUME_PARSE_PER_USER = RateLimit("resume-parse:user", limit=10, window_seconds=_HOUR)
CAREER_ARC_PARSE_PER_USER = RateLimit("career-arc-parse:user", limit=10, window_seconds=_HOUR)
# Each research run spends model calls and paid web searches.
GOAL_RESEARCH_PER_USER = RateLimit("goal-research:user", limit=10, window_seconds=_HOUR)
FOUNDER_RUN_PER_USER = RateLimit("founder-run:user", limit=30, window_seconds=_HOUR)
# A reply to a customer: one or two model calls.
FOUNDER_WRITE_PER_USER = RateLimit("founder-write:user", limit=40, window_seconds=_HOUR)
# A check fetches up to ten pages of the founder's own site.
FOUNDER_SITE_CHECK_PER_USER = RateLimit("founder-site-check:user", limit=30, window_seconds=_HOUR)
# Reminders and notification switches: database writes only.
FOUNDER_REMINDER_PER_USER = RateLimit("founder-reminder:user", limit=200, window_seconds=_HOUR)
# Each meet people search spends up to about 200 Olostep credits.
MEET_PEOPLE_RUN_PER_USER = RateLimit(
    "meet-people-run:user", limit=settings.meet_people_runs_per_day, window_seconds=24 * _HOUR
)
# A preparation, summary, reply or introduction: one model call each.
MEET_PEOPLE_WRITE_PER_USER = RateLimit("meet-people-write:user", limit=40, window_seconds=_HOUR)
CONTACT_SEARCH_PER_USER = RateLimit("contact-search:user", limit=30, window_seconds=_HOUR)
# Reads the company's pages and the public web: about 60 page credits a search.
JOB_PEOPLE_PER_USER = RateLimit("job-people:user", limit=10, window_seconds=_HOUR)
ENRICH_PERSON_PER_USER = RateLimit("enrich-person:user", limit=60, window_seconds=_HOUR)
# Free (no provider call) but a write: only stops scripted use.
PERSON_OUTCOME_PER_USER = RateLimit("person-outcome:user", limit=120, window_seconds=_HOUR)

# Saving a key calls the provider to check it: unlimited, the save route is a
# free oracle for testing stolen keys.
KEY_SAVE_PER_USER = RateLimit("key-save:user", limit=10, window_seconds=_HOUR)

# "Found for you" on the profile page: a lookup, or one pasted page and maybe its resume.
PROFILE_LOOKUP_PER_USER = RateLimit("profile-lookup:user", limit=5, window_seconds=_HOUR)
PROFILE_LINK_PER_USER = RateLimit("profile-link:user", limit=20, window_seconds=_HOUR)
# Each search spends paid credits; profile_name_search_daily_cap limits everyone together.
PROFILE_NAME_SEARCH_PER_USER = RateLimit(
    "profile-name-search:user",
    limit=3,
    window_seconds=24 * _HOUR,
    reason="You have searched three times today.",
)
# The signup lookup rerun and the free-text read each cost a fetch or a model call.
ONBOARDING_LOOKUP_RETRY_PER_USER = RateLimit(
    "onboarding-lookup-retry:user", limit=5, window_seconds=_HOUR
)
ONBOARDING_LINK_PER_USER = RateLimit("onboarding-link:user", limit=30, window_seconds=_HOUR)
ONBOARDING_COMPLETE_PER_USER = RateLimit("onboarding-complete:user", limit=10, window_seconds=_HOUR)
ONBOARDING_UNDERSTAND_PER_USER = RateLimit(
    "onboarding-understand:user", limit=20, window_seconds=_HOUR
)
# Suggestions are asked for as the person types, so this is higher than the other reads.
ONBOARDING_SUGGEST_PER_USER = RateLimit("onboarding-suggest:user", limit=60, window_seconds=_HOUR)
# Each intake turn is one model call on the platform's intake key.
ONBOARDING_INTAKE_PER_USER = RateLimit("onboarding-intake:user", limit=30, window_seconds=_HOUR)
# A conversation starts when the first turn is answered; counted in a 24 hour window.
ONBOARDING_INTAKE_SESSION_PER_USER = RateLimit(
    "onboarding-intake-session:user",
    limit=settings.intake_sessions_per_day,
    window_seconds=24 * _HOUR,
)
