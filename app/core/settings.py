"""pydantic-settings config for the database, auth, and outbound Google
integrations. core/config.py holds the research pipeline's own settings."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"

# The only OpenAI models Introlee runs, on the platform key or a user's own.
# gpt-4o and gpt-4.1 shut down in the API on 14 January 2027.
OPENAI_MODELS = frozenset({"gpt-6-luna"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore")

    database_url: str = ""
    # Connection string for arq's job queue, same "persistent connection
    # config" reasoning as database_url, not a pipeline timeout.
    redis_url: str = "redis://localhost:6379"
    # arq's default name, kept so jobs already queued in a deployed Redis
    # stay visible to the worker. inroad-sourcing uses its own queue.
    arq_queue_name: str = Field(default="arq:queue", validation_alias="INROAD_ARQ_QUEUE_NAME")

    # inroad-sourcing's internal research API. Empty leaves the client
    # unconfigured; it also needs the A-03 service key below.
    sourcing_base_url: str = Field(default="", validation_alias="INROAD_SOURCING_BASE_URL")
    sourcing_connect_timeout_seconds: float = Field(
        default=3.0, gt=0, validation_alias="INROAD_SOURCING_CONNECT_TIMEOUT_SECONDS"
    )
    sourcing_read_timeout_seconds: float = Field(
        default=10.0, gt=0, validation_alias="INROAD_SOURCING_READ_TIMEOUT_SECONDS"
    )
    sourcing_max_attempts: int = Field(
        default=3, ge=1, le=5, validation_alias="INROAD_SOURCING_MAX_ATTEMPTS"
    )
    # Which pipeline company research uses. "legacy" keeps services/research.py;
    # "sourcing" submits to inroad-sourcing and maps its facts into the dossier.
    # The default is sourcing; "legacy" is the explicit compatibility path,
    # kept until a separately approved cutover removes it. Neither falls back
    # to the other.
    research_backend: Literal["legacy", "sourcing"] = Field(
        default="sourcing", validation_alias="INROAD_RESEARCH_BACKEND"
    )
    # Shared public research younger than this is reused instead of
    # researched again (sourcing's shortest category freshness: hiring).
    research_max_age_seconds: int = Field(
        default=86400, ge=0, le=30 * 86400, validation_alias="INROAD_RESEARCH_MAX_AGE_SECONDS"
    )
    # How the streamed research route runs: "job" hands the work to the API
    # worker (survives an API restart; the browser can reconnect), "inline"
    # keeps the old in-process task. Legacy research is always inline.
    research_orchestration: Literal["job", "inline"] = Field(
        default="job", validation_alias="INROAD_RESEARCH_ORCHESTRATION"
    )
    # Where job matching finds candidate companies: "sourcing" sends a
    # structured, non-sensitive request to inroad-sourcing's discovery;
    # "legacy" keeps the API's own Olostep search and LLM extraction.
    match_discovery_backend: Literal["legacy", "sourcing"] = Field(
        default="sourcing", validation_alias="INROAD_MATCH_DISCOVERY_BACKEND"
    )
    # How many matched companies are researched at once. Each one starts its own
    # people run, and sourcing runs only a few of those at a time.
    # A scan that finds fewer than this many fitting companies searches again with
    # the adjacent roles the person's target accepts. 0 turns that off.
    match_widen_below: int = Field(
        default=1, ge=0, le=5, validation_alias="INROAD_MATCH_WIDEN_BELOW"
    )
    # Goals a person can have running at once; a paused or finished goal frees a slot.
    goals_max_active: int = Field(
        default=3, ge=1, le=20, validation_alias="INROAD_GOALS_MAX_ACTIVE"
    )
    # The same address is not emailed from a second goal inside this window.
    contact_window_days: int = Field(
        default=30, ge=0, le=365, validation_alias="INROAD_CONTACT_WINDOW_DAYS"
    )
    # The signup lookup: reads public facts about a verified address. Off
    # leaves the draft empty and the person fills it in themselves.
    onboarding_lookup_enabled: bool = Field(
        default=True, validation_alias="INROAD_ONBOARDING_LOOKUP_ENABLED"
    )
    # Looks the verified address up on Gravatar (by hash) and GitHub (public email).
    onboarding_person_lookup_enabled: bool = Field(
        default=True, validation_alias="INROAD_ONBOARDING_PERSON_LOOKUP_ENABLED"
    )
    # Both optional. A GitHub token with no scopes and a Gravatar API key raise the
    # providers' limits from dozens to thousands of requests an hour.
    github_token: str = Field(default="", validation_alias="INROAD_GITHUB_TOKEN")
    gravatar_api_key: str = Field(default="", validation_alias="INROAD_GRAVATAR_API_KEY")
    # Search by name on the profile page. It sends the person's name and their company or
    # city to Tavily, only when they ask, and needs the key as well as the switch.
    profile_name_search_enabled: bool = Field(
        default=False, validation_alias="INROAD_PROFILE_NAME_SEARCH_ENABLED"
    )
    tavily_api_key: str = Field(default="", validation_alias="INROAD_TAVILY_API_KEY")
    # Searches a day for all users together. Each one spends 2 Tavily credits, so 15 a
    # day stays inside the free 1,000 a month.
    profile_name_search_daily_cap: int = Field(
        default=15, ge=0, validation_alias="INROAD_PROFILE_NAME_SEARCH_DAILY_CAP"
    )
    onboarding_lookup_timeout_seconds: float = Field(
        default=15.0, gt=0, le=120, validation_alias="INROAD_ONBOARDING_LOOKUP_TIMEOUT_SECONDS"
    )
    # Suggested answers under the setup questions, one model call each. Off: the screens
    # show their fixed suggestions.
    onboarding_suggest_enabled: bool = Field(
        default=True, validation_alias="INROAD_ONBOARDING_SUGGEST_ENABLED"
    )
    # The adaptive intake conversation on the first screen, run by inroad-agents on its own
    # key. Off: onboarding keeps its two fixed questions.
    intake_enabled: bool = Field(default=False, validation_alias="INROAD_INTAKE_ENABLED")
    # Intake conversations one person may start in 24 hours.
    intake_sessions_per_day: int = Field(
        default=3, ge=1, le=50, validation_alias="INROAD_INTAKE_SESSIONS_PER_DAY"
    )
    # Model calls one conversation may use before the fixed questions take over.
    intake_max_turns_per_session: int = Field(
        default=8, ge=1, le=30, validation_alias="INROAD_INTAKE_MAX_TURNS_PER_SESSION"
    )
    # Unconfirmed lookup data is deleted after this long.
    onboarding_draft_ttl_hours: int = Field(
        default=24, ge=1, le=168, validation_alias="INROAD_ONBOARDING_DRAFT_TTL_HOURS"
    )
    # Emails one person may send in any rolling 24 hours, across all goals.
    send_daily_cap: int = Field(default=30, ge=1, le=500, validation_alias="INROAD_SEND_DAILY_CAP")
    # Sender protection (services/send_guard.py). The trust gate refuses
    # guessed and bounced addresses, and risky ones unless the user insists.
    send_trust_gate_enabled: bool = Field(
        default=True, validation_alias="INROAD_SEND_TRUST_GATE_ENABLED"
    )
    # Seconds between two sends from one user.
    send_min_gap_seconds: int = Field(
        default=120, ge=0, le=3600, validation_alias="INROAD_SEND_MIN_GAP_SECONDS"
    )
    # A new sender's slow start: under 7 days up to 10 a day, under 14 up to 20,
    # then send_daily_cap. Days count from the user's first send.
    send_ramp_days: tuple[int, int] = Field(
        default=(7, 14), validation_alias="INROAD_SEND_RAMP_DAYS"
    )
    send_ramp_caps: tuple[int, int] = Field(
        default=(10, 20), validation_alias="INROAD_SEND_RAMP_CAPS"
    )
    # Sending pauses when this many of the last send_bounce_window sends
    # bounced within send_bounce_days.
    send_bounce_window: int = Field(
        default=20, ge=1, le=500, validation_alias="INROAD_SEND_BOUNCE_WINDOW"
    )
    send_bounce_limit: int = Field(
        default=2, ge=1, le=100, validation_alias="INROAD_SEND_BOUNCE_LIMIT"
    )
    send_bounce_days: int = Field(
        default=7, ge=1, le=90, validation_alias="INROAD_SEND_BOUNCE_DAYS"
    )
    # Follow-ups after the first email, at most, whatever the person's cadence
    # says. The cadence options (1, 2, 3) sit at or under it.
    followups_max: int = Field(default=3, ge=0, le=10, validation_alias="INROAD_FOLLOWUPS_MAX")
    # Goal runs working at once for one person, across all their goals. Extra
    # runs stay pending until the dispatcher cron finds a free slot.
    max_concurrent_runs_per_user: int = Field(
        default=2, ge=1, le=10, validation_alias="INROAD_MAX_CONCURRENT_RUNS_PER_USER"
    )
    # The first scan starts on the server when a profile is saved for the first
    # time, so it runs even if the browser closes. The browser then finds that
    # run instead of starting another.
    match_start_on_profile_save: bool = Field(
        default=True, validation_alias="INROAD_MATCH_START_ON_PROFILE_SAVE"
    )
    # One email when a person's first scan has researched companies for them.
    match_ready_email_enabled: bool = Field(
        default=True, validation_alias="INROAD_MATCH_READY_EMAIL_ENABLED"
    )
    # The founder's emails: a new answer, a morning summary and the Friday
    # report (app/journeys/founder/emails.py). Off until the operator turns it on.
    founder_email_enabled: bool = Field(
        default=False, validation_alias="INROAD_FOUNDER_EMAIL_ENABLED"
    )
    match_research_concurrency: int = Field(
        default=2, ge=1, le=5, validation_alias="INROAD_MATCH_RESEARCH_CONCURRENCY"
    )
    sourcing_discovery_timeout_seconds: float = Field(
        default=180.0, gt=0, validation_alias="INROAD_SOURCING_DISCOVERY_TIMEOUT_SECONDS"
    )
    sourcing_research_timeout_seconds: float = Field(
        default=420.0, gt=0, validation_alias="INROAD_SOURCING_RESEARCH_TIMEOUT_SECONDS"
    )
    # Sourcing's customer search deadline (600 s) plus room for the queue.
    sourcing_customer_search_timeout_seconds: float = Field(
        default=720.0, gt=0, validation_alias="INROAD_SOURCING_CUSTOMER_SEARCH_TIMEOUT_SECONDS"
    )
    # Sourcing's people search deadline (180 s) plus room for the queue.
    sourcing_people_search_timeout_seconds: float = Field(
        default=240.0, gt=0, validation_alias="INROAD_SOURCING_PEOPLE_SEARCH_TIMEOUT_SECONDS"
    )

    # inroad-intelligence (opportunity alerts). Empty leaves the sync job a
    # no-op; it signs with the same A-03 key as sourcing calls.
    intelligence_base_url: str = Field(default="", validation_alias="INROAD_INTELLIGENCE_BASE_URL")
    # inroad-agents: the super agent and Ask Introlee. Off means goal runs use the
    # journeys' fixed pipelines and Ask Introlee answers 503.
    agents_base_url: str = Field(default="", validation_alias="INROAD_AGENTS_BASE_URL")
    # Explore: copy the industries inroad-sourcing publishes
    # (app/pipelines/industry_explore/jobs/copy_industries.py). Off by default.
    explore_copy_enabled: bool = Field(
        default=False, validation_alias="INROAD_EXPLORE_COPY_ENABLED"
    )
    agents_enabled: bool = Field(default=False, validation_alias="INROAD_AGENTS_ENABLED")
    # The job seeker readiness check: how complete the profile is for a search,
    # and the few questions that make the first search better. Off: its routes
    # answer 404 and nothing else changes.
    job_seeker_readiness_enabled: bool = Field(
        default=False, validation_alias="INROAD_JOB_SEEKER_READINESS_ENABLED"
    )
    # Matching also asks sourcing's opportunity index (open roles, hiring
    # posts) beside discovery; what it returns goes through the same fit check.
    # Off: matching is unchanged. Needs OPPORTUNITY_INDEX_ENABLED in sourcing.
    job_seeker_evidence_enabled: bool = Field(
        default=False, validation_alias="INROAD_JOB_SEEKER_EVIDENCE_ENABLED"
    )
    job_seeker_evidence_timeout_seconds: float = Field(
        default=8.0, gt=0, le=30, validation_alias="INROAD_JOB_SEEKER_EVIDENCE_TIMEOUT_SECONDS"
    )
    # The daily review: each user who opted in and has an active goal is handed to
    # agents once a day (new matches when stale, the day's drafts). Off like the
    # other crons.
    agents_daily_review_enabled: bool = Field(
        default=False, validation_alias="INROAD_AGENTS_DAILY_REVIEW_ENABLED"
    )
    # At most this many reviews are started per run, spread over this many seconds,
    # so a large user base is a steady trickle rather than one burst of model calls.
    agents_daily_review_max_users: int = Field(
        default=500, ge=1, validation_alias="INROAD_AGENTS_DAILY_REVIEW_MAX_USERS"
    )
    agents_daily_review_spread_seconds: int = Field(
        default=3600, ge=0, le=3600, validation_alias="INROAD_AGENTS_DAILY_REVIEW_SPREAD_SECONDS"
    )
    agents_daily_review_hour_utc: int = Field(
        default=6, ge=0, le=23, validation_alias="INROAD_AGENTS_DAILY_REVIEW_HOUR_UTC"
    )
    agents_timeout_seconds: float = Field(
        default=15.0, gt=0, validation_alias="INROAD_AGENTS_TIMEOUT_SECONDS"
    )
    # A-03 for calls INTO this API from inroad-agents: its public key only, and the
    # callers allowed on /internal/v1. Empty means every internal route answers 503.
    agents_trusted_issuers: str = Field(
        default="", validation_alias="INROAD_AGENTS_TRUSTED_ISSUERS"
    )
    agents_callers: list[str] = Field(
        default_factory=list, validation_alias="INROAD_AGENTS_CALLERS"
    )
    intelligence_timeout_seconds: float = Field(
        default=10.0, gt=0, validation_alias="INROAD_INTELLIGENCE_TIMEOUT_SECONDS"
    )

    # A-03 service tokens (core/service_tokens.py). An Ed25519 key of its
    # own, generated by scripts/generate_service_keypair.py: never JWT_SECRET
    # and never derived from it. Unset leaves service calls unavailable.
    service_token_issuer: str = Field(
        default="inroad-api", validation_alias="INROAD_SERVICE_TOKEN_ISSUER"
    )
    service_token_key_id: str = Field(default="", validation_alias="INROAD_SERVICE_TOKEN_KEY_ID")
    service_token_private_key: SecretStr = Field(
        default=SecretStr(""), validation_alias="INROAD_SERVICE_TOKEN_PRIVATE_KEY"
    )
    service_token_lifetime_seconds: int = Field(
        default=120, ge=60, le=900, validation_alias="INROAD_SERVICE_TOKEN_LIFETIME_SECONDS"
    )
    jwt_secret: str = ""

    # The public API never exposes the admin router. A second deployment of
    # this same image opts in explicitly and uses an independent session
    # secret. Keeping this false by default makes an accidental public admin
    # surface impossible through ordinary configuration drift.
    admin_enabled: bool = Field(default=False, validation_alias="INROAD_ADMIN_ENABLED")
    admin_jwt_secret: str = Field(default="", validation_alias="INROAD_ADMIN_JWT_SECRET")
    admin_app_url: str = Field(default="", validation_alias="INROAD_ADMIN_APP_URL")
    admin_google_redirect_uri: str = Field(
        default="", validation_alias="INROAD_ADMIN_GOOGLE_REDIRECT_URI"
    )
    # Used only by the admin deployment's service-to-service calls.
    # Keeping it separate now prevents the public API's signing identity from
    # ever gaining admin scopes later.
    admin_service_token_key_id: str = Field(
        default="", validation_alias="INROAD_ADMIN_SERVICE_TOKEN_KEY_ID"
    )
    admin_service_token_private_key: SecretStr = Field(
        default=SecretStr(""), validation_alias="INROAD_ADMIN_SERVICE_TOKEN_PRIVATE_KEY"
    )
    # The database role the app runs as, when it is not the one that owns the
    # tables. The admin migration takes away its right to change audit rows.
    admin_db_role: str = Field(default="", validation_alias="INROAD_ADMIN_DB_ROLE")
    fernet_key: str = ""
    env: str = "development"

    # Request limits (core/rate_limit_policies.py), counted in Redis.
    rate_limit_enabled: bool = Field(default=True, validation_alias="INROAD_RATE_LIMIT_ENABLED")
    # Meet people searches one person may start per 24 hours. Each search can
    # spend about 200 Olostep credits, so raise it knowingly.
    meet_people_runs_per_day: int = Field(
        default=50, ge=1, le=1000, validation_alias="INROAD_MEET_PEOPLE_RUNS_PER_DAY"
    )
    # How many reverse proxies in front of this API append to X-Forwarded-For.
    # 0 trusts no header and uses the socket address; set it to the real hop
    # count when deployed, or every user shares the proxy's address.
    trusted_proxy_hops: int = Field(
        default=0, ge=0, le=5, validation_alias="INROAD_TRUSTED_PROXY_HOPS"
    )

    # Provider lookups (Apollo, Hunter) one user may spend per calendar month
    # on their own keys; each provider call counts one. 0 blocks them all.
    enrichment_monthly_cap: int = Field(
        default=100, ge=0, validation_alias="INROAD_ENRICHMENT_MONTHLY_CAP"
    )

    # Billing (app/billing). Off: nothing is charged, no plan is shown and every feature
    # is open, which is how a self-hosted copy runs. Every number below can change without
    # a deploy of new code; credits already bought keep their amount and expiry.
    billing_enabled: bool = Field(default=False, validation_alias="INROAD_BILLING_ENABLED")
    polar_server: Literal["sandbox", "production"] = Field(
        default="sandbox", validation_alias="POLAR_SERVER"
    )
    polar_access_token: SecretStr = Field(
        default=SecretStr(""), validation_alias="POLAR_ACCESS_TOKEN"
    )
    polar_webhook_secret: SecretStr = Field(
        default=SecretStr(""), validation_alias="POLAR_WEBHOOK_SECRET"
    )
    polar_product_pro: str = Field(default="", validation_alias="POLAR_PRODUCT_PRO")
    polar_product_pack_small: str = Field(default="", validation_alias="POLAR_PRODUCT_PACK_SMALL")
    polar_product_pack_large: str = Field(default="", validation_alias="POLAR_PRODUCT_PACK_LARGE")

    # What a person without Pro may start each calendar month before credits are needed.
    free_drafts: int = Field(default=5, ge=0, validation_alias="INROAD_FREE_DRAFTS")
    free_company_research: int = Field(
        default=3, ge=0, validation_alias="INROAD_FREE_COMPANY_RESEARCH"
    )
    free_job_searches: int = Field(default=3, ge=0, validation_alias="INROAD_FREE_JOB_SEARCHES")
    free_customer_searches: int = Field(
        default=3, ge=0, validation_alias="INROAD_FREE_CUSTOMER_SEARCHES"
    )
    free_people_searches: int = Field(
        default=3, ge=0, validation_alias="INROAD_FREE_PEOPLE_SEARCHES"
    )
    # Files and pictures attached in Ask. Resume and product files are never charged.
    free_ask_files: int = Field(default=0, ge=0, validation_alias="INROAD_FREE_ASK_FILES")
    # Searches one person may start an hour while billing is on. They share one search quota.
    billing_searches_per_hour: int = Field(
        default=20, ge=1, le=1000, validation_alias="INROAD_BILLING_SEARCHES_PER_HOUR"
    )
    # Work that starts by itself (daily review, daily drafting, scheduled searches) runs only
    # for people with Pro or credits left, so it never uses up someone's free runs unseen.
    automatic_work_needs_plan: bool = Field(
        default=True, validation_alias="INROAD_AUTOMATIC_WORK_NEEDS_PLAN"
    )
    # Only Pro may attach them. A pack's credits do not unlock it.
    ask_files_need_pro: bool = Field(default=True, validation_alias="INROAD_ASK_FILES_NEED_PRO")
    # What each action costs in credits. 0 makes it free.
    credits_draft: int = Field(default=1, ge=0, validation_alias="INROAD_CREDITS_DRAFT")
    credits_company_research: int = Field(
        default=5, ge=0, validation_alias="INROAD_CREDITS_COMPANY_RESEARCH"
    )
    credits_job_search: int = Field(default=10, ge=0, validation_alias="INROAD_CREDITS_JOB_SEARCH")
    credits_customer_search: int = Field(
        default=20, ge=0, validation_alias="INROAD_CREDITS_CUSTOMER_SEARCH"
    )
    credits_people_search: int = Field(
        default=20, ge=0, validation_alias="INROAD_CREDITS_PEOPLE_SEARCH"
    )
    credits_ask_file: int = Field(default=2, ge=0, validation_alias="INROAD_CREDITS_ASK_FILE")
    # Prices in US cents, sent to Polar with each checkout, so this is the only place they live.
    # Someone already on Pro keeps the price they signed up at.
    pro_price_cents: int = Field(default=1900, ge=50, validation_alias="INROAD_PRO_PRICE_CENTS")
    pro_monthly_credits: int = Field(default=800, ge=1, validation_alias="INROAD_PRO_CREDITS")
    pack_small_price_cents: int = Field(
        default=1000, ge=50, validation_alias="INROAD_PACK_SMALL_PRICE_CENTS"
    )
    pack_small_credits: int = Field(default=350, ge=1, validation_alias="INROAD_PACK_SMALL_CREDITS")
    pack_large_price_cents: int = Field(
        default=2500, ge=50, validation_alias="INROAD_PACK_LARGE_PRICE_CENTS"
    )
    pack_large_credits: int = Field(
        default=1000, ge=1, validation_alias="INROAD_PACK_LARGE_CREDITS"
    )
    pack_valid_days: int = Field(default=30, ge=1, validation_alias="INROAD_PACK_VALID_DAYS")

    # Where the frontend runs. Verification and reset links point here, and
    # the Google callback bounces back through it.
    app_url: str = "http://localhost:3000"

    google_client_id: str = ""
    google_client_secret: str = ""
    # Must match a redirect URI registered on the Google client exactly.
    # Points at the backend, not the frontend: the code-for-token exchange
    # needs the client secret, which never goes to a browser.
    google_redirect_uri: str = "http://127.0.0.1:8000/api/auth/google/callback"

    # A dedicated sender account (e.g. no-reply@), authorized once offline
    # for gmail.send. Unrelated to a user's own Gmail connection for
    # outreach: auth email has no signed-in user to send as.
    gmail_sender_email: str = ""
    gmail_refresh_token: str = ""

    # A user's own Gmail, connected for outreach. Uses the Google client
    # above; only this redirect URI is specific to the connector, and it has
    # to be registered on that same client.
    gmail_redirect_uri: str = "http://127.0.0.1:8000/api/connections/gmail/oauth/callback"

    # Apollo OAuth client, registered per-app in Apollo's own Settings >
    # Integrations > API Keys > OAuth registration. Unlike Google's client,
    # this isn't for signing in - it's what lets a user connect their own
    # Apollo account for enrichment, same shape as the flow otherwise.
    apollo_client_id: str = ""
    apollo_client_secret: str = ""
    apollo_redirect_uri: str = "http://127.0.0.1:8000/api/connections/apollo/oauth/callback"

    # openai | modelscope | groq | gemini | claude | xai
    llm_provider: str = "modelscope"
    # Resume parsing always runs on the platform key, never a user's own, on
    # this provider (it gave the best parses). Needs that provider's key set.
    resume_parse_llm_provider: str = "gemini"

    # Every completion sets this explicitly. Relying on a provider default is
    # how a resume comes back truncated but still valid JSON.
    llm_max_output_tokens: int = 8192
    llm_timeout_seconds: float = 120.0
    # AI Discover chips: cache lifetime and the longest the model may take.
    ai_chips_cache_ttl_seconds: int = 86400
    ai_chips_timeout_seconds: float = 20.0

    openai_api_key: str = ""
    # Must be in OPENAI_MODELS. Runs with reasoning off (see OpenAIProvider).
    openai_model: str = "gpt-6-luna"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    claude_api_key: str = ""
    # Small and fast on purpose, same reasoning as groq_model and
    # openai_model: this interface does structured extraction, not
    # open-ended reasoning.
    claude_model: str = "claude-haiku-4-5-20251001"

    modelscope_api_key: str = ""
    modelscope_base_url: str = "https://api-inference.modelscope.ai/v1"
    # Not an ambassador-program model: Qwen-Ambassador/Qwen3.7-Plus was the
    # default until the account's access to it lapsed, and ModelScope answers
    # 403 "does not have access to this model" for a model outside the
    # account's entitlements, key valid or not.
    modelscope_model: str = "Qwen/Qwen3-235B-A22B-Instruct-2507"
    # Extraction has nothing to reason about, and reasoning tokens come out of
    # the same budget as the JSON, which is what makes a long resume truncate.
    # Set false if the gateway ever rejects the parameter outright.
    modelscope_disable_thinking: bool = True

    groq_api_key: str = ""
    # Small and fast on purpose: this interface does structured extraction,
    # not open-ended reasoning.
    groq_model: str = "openai/gpt-oss-20b"

    # Grok, made by xAI. Not Groq above, which is another company.
    xai_api_key: str = ""
    xai_model: str = "grok-4.20-non-reasoning"

    @model_validator(mode="after")
    def validate_admin_settings(self) -> Settings:
        """Fail closed only for the dedicated admin deployment.

        The public deployment intentionally has no admin secret at all. Once
        an operator enables the router, partial configuration must be a boot
        failure rather than an accidentally weakened sign-in flow.
        """
        if not self.admin_enabled:
            return self
        required = {
            "INROAD_ADMIN_JWT_SECRET": self.admin_jwt_secret,
            "INROAD_ADMIN_APP_URL": self.admin_app_url,
            "INROAD_ADMIN_GOOGLE_REDIRECT_URI": self.admin_google_redirect_uri,
            "INROAD_ADMIN_SERVICE_TOKEN_KEY_ID": self.admin_service_token_key_id,
            "INROAD_ADMIN_SERVICE_TOKEN_PRIVATE_KEY": (
                self.admin_service_token_private_key.get_secret_value()
            ),
        }
        missing = ", ".join(name for name, value in required.items() if not value)
        if missing:
            raise ValueError(f"admin deployment is missing: {missing}")
        if not self.google_client_id or not self.google_client_secret:
            raise ValueError("admin deployment requires GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET")
        if len(self.admin_jwt_secret) < 32:
            raise ValueError("INROAD_ADMIN_JWT_SECRET must be at least 32 characters")
        if self.admin_jwt_secret == self.jwt_secret:
            raise ValueError("INROAD_ADMIN_JWT_SECRET must differ from JWT_SECRET")
        if (
            self.admin_service_token_private_key.get_secret_value()
            == self.service_token_private_key.get_secret_value()
        ):
            raise ValueError(
                "INROAD_ADMIN_SERVICE_TOKEN_PRIVATE_KEY must differ from "
                "INROAD_SERVICE_TOKEN_PRIVATE_KEY"
            )
        if self.admin_service_token_key_id == self.service_token_key_id:
            raise ValueError(
                "INROAD_ADMIN_SERVICE_TOKEN_KEY_ID must differ from INROAD_SERVICE_TOKEN_KEY_ID"
            )
        return self

    @model_validator(mode="after")
    def _openai_model_is_supported(self) -> Settings:
        if self.openai_model not in OPENAI_MODELS:
            raise ValueError(
                f"OPENAI_MODEL must be one of {sorted(OPENAI_MODELS)}, got {self.openai_model!r}"
            )
        return self

    @model_validator(mode="after")
    def _require_secrets_outside_development(self) -> Settings:
        # An empty JWT_SECRET would let anyone forge access tokens, and an empty
        # FERNET_KEY cannot protect stored credentials. Fail at startup instead.
        if self.env.lower() in {"development", "dev", "local", "test", "testing"}:
            return self
        missing = [
            name
            for name, value in (("JWT_SECRET", self.jwt_secret), ("FERNET_KEY", self.fernet_key))
            if not value.strip()
        ]
        if missing:
            raise ValueError(
                f"{' and '.join(missing)} must be set when ENV={self.env!r}. "
                "Only ENV=development may run without them."
            )
        return self


settings = Settings()
