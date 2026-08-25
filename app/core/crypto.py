"""Fernet encrypt/decrypt for per-user provider credentials at rest, per
CLAUDE.md's "Secrets" (independent from JWT_SECRET, never derived)."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from app.core.settings import settings


class DecryptionError(Exception):
    pass


def _fernet() -> Fernet:
    # Built fresh per call, not cached at import time, so a test can
    # monkeypatch settings.fernet_key the same way test_google_oauth.py
    # monkeypatches settings.jwt_secret.
    if not settings.fernet_key:
        raise RuntimeError("FERNET_KEY is not configured")
    return Fernet(settings.fernet_key.encode())


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise DecryptionError("Stored credential could not be decrypted") from exc
