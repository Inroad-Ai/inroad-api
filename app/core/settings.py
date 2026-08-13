"""pydantic-settings config for the new Postgres/SQLAlchemy stack.

Separate from core/config.py on purpose: that module backs the existing
Supabase-era code path and isn't touched during this migration. This one
backs the new path being built up alongside it. The two get merged once the
migration is complete and core/config.py is retired.
"""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore")

    database_url: str = ""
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
    google_redirect_uri: str = "http://127.0.0.1:8000/api/v2/auth/google/callback"

    # A dedicated sender account (e.g. no-reply@), authorized once offline
    # for gmail.send. Unrelated to a user's own Gmail connection for
    # outreach: auth email has no signed-in user to send as.
    gmail_sender_email: str = ""
    gmail_refresh_token: str = ""


settings = Settings()
