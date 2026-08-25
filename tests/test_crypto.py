"""Fernet round-trip exercised for real, not mocked - this is the security
boundary for a stored API key."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app.core import crypto
from app.core.settings import settings


@pytest.fixture(autouse=True)
def fernet_settings(monkeypatch):
    monkeypatch.setattr(settings, "fernet_key", Fernet.generate_key().decode())


def test_encrypt_decrypt_roundtrips():
    ciphertext = crypto.encrypt("sk-live-abc123")

    assert ciphertext != "sk-live-abc123"
    assert crypto.decrypt(ciphertext) == "sk-live-abc123"


def test_decrypt_rejects_a_token_encrypted_under_a_different_key(monkeypatch):
    ciphertext = crypto.encrypt("sk-live-abc123")
    monkeypatch.setattr(settings, "fernet_key", Fernet.generate_key().decode())

    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt(ciphertext)


def test_encrypt_without_a_configured_key_raises(monkeypatch):
    monkeypatch.setattr(settings, "fernet_key", "")

    with pytest.raises(RuntimeError):
        crypto.encrypt("sk-live-abc123")
