from __future__ import annotations

from datetime import UTC, datetime

from app.schemas.onboarding import FoundRow

SOURCE_NAME = "Your Google account"
SOURCE_URL = "https://myaccount.google.com/personal-info"


def name_row(name: str | None) -> FoundRow | None:
    """The name Google already holds for the account the person signed in with."""
    cleaned = (name or "").strip()
    if not cleaned:
        return None
    return FoundRow(
        key="name",
        value=cleaned,
        source="connected",
        source_name=SOURCE_NAME,
        source_url=SOURCE_URL,
        read_at=datetime.now(UTC),
    )
