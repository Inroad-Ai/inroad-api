from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.settings import Settings


def _enabled_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INROAD_ADMIN_ENABLED", "true")
    monkeypatch.setenv("INROAD_ADMIN_JWT_SECRET", "a" * 48)
    monkeypatch.setenv("JWT_SECRET", "u" * 48)
    monkeypatch.setenv("INROAD_ADMIN_APP_URL", "https://admin.example.com")
    monkeypatch.setenv(
        "INROAD_ADMIN_GOOGLE_REDIRECT_URI",
        "https://admin-api.example.com/admin/auth/google/callback",
    )
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("INROAD_ADMIN_SERVICE_TOKEN_KEY_ID", "admin-key")
    monkeypatch.setenv("INROAD_ADMIN_SERVICE_TOKEN_PRIVATE_KEY", "a" * 43)
    monkeypatch.setenv("INROAD_SERVICE_TOKEN_KEY_ID", "api-key")
    monkeypatch.setenv("INROAD_SERVICE_TOKEN_PRIVATE_KEY", "b" * 43)


def test_admin_settings_fail_closed_when_enabled(monkeypatch: pytest.MonkeyPatch):
    _enabled_environment(monkeypatch)
    settings = Settings(_env_file=None)
    assert settings.admin_enabled is True


def test_admin_settings_reject_reused_secrets(monkeypatch: pytest.MonkeyPatch):
    _enabled_environment(monkeypatch)
    monkeypatch.setenv("INROAD_ADMIN_JWT_SECRET", "u" * 48)
    with pytest.raises(ValidationError, match="must differ from JWT_SECRET"):
        Settings(_env_file=None)

    _enabled_environment(monkeypatch)
    monkeypatch.setenv("INROAD_ADMIN_SERVICE_TOKEN_PRIVATE_KEY", "b" * 43)
    with pytest.raises(ValidationError, match="must differ"):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "name",
    (
        "INROAD_ADMIN_JWT_SECRET",
        "INROAD_ADMIN_APP_URL",
        "INROAD_ADMIN_GOOGLE_REDIRECT_URI",
        "INROAD_ADMIN_SERVICE_TOKEN_KEY_ID",
        "INROAD_ADMIN_SERVICE_TOKEN_PRIVATE_KEY",
    ),
)
def test_admin_settings_reject_each_missing_required_value(
    monkeypatch: pytest.MonkeyPatch, name: str
):
    _enabled_environment(monkeypatch)
    monkeypatch.delenv(name)
    with pytest.raises(ValidationError, match="admin deployment is missing"):
        Settings(_env_file=None)


def test_admin_settings_reject_a_short_session_secret(monkeypatch: pytest.MonkeyPatch):
    _enabled_environment(monkeypatch)
    monkeypatch.setenv("INROAD_ADMIN_JWT_SECRET", "short")
    with pytest.raises(ValidationError, match="at least 32"):
        Settings(_env_file=None)
