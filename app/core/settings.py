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


settings = Settings()
