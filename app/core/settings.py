"""pydantic-settings config for the database, auth, and outbound Google
integrations. core/config.py holds the research pipeline's own settings."""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore")

    database_url: str = ""
    # Connection string for arq's job queue, same "persistent connection
    # config" reasoning as database_url, not a pipeline timeout.
    redis_url: str = "redis://localhost:6379"
    jwt_secret: str = ""
    fernet_key: str = ""
    env: str = "development"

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

    # openai | modelscope | groq | gemini | claude
    llm_provider: str = "modelscope"

    # Every completion sets this explicitly. Relying on a provider default is
    # how a resume comes back truncated but still valid JSON.
    llm_max_output_tokens: int = 8192
    llm_timeout_seconds: float = 120.0

    openai_api_key: str = ""
    # Small and fast on purpose, same reasoning as groq_model: this interface
    # does structured extraction, not open-ended reasoning. Must be a model
    # that accepts max_tokens - OpenAI's reasoning models (the o-series and
    # similar) reject it and want max_completion_tokens instead, which this
    # provider does not send.
    openai_model: str = "gpt-4o-mini"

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


settings = Settings()
