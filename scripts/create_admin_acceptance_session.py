"""Create a disposable browser-session fixture for the local acceptance profile.

This is deliberately not an HTTP endpoint and refuses every non-development
environment.  The local launcher calls it only for the disposable acceptance
database, then stores its output in a mode-600 state file for Playwright.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

from app.core.admin_security import create_admin_session_token
from app.core.settings import settings
from app.db.admin import admin_sessions, admin_users
from app.db.session import async_session_factory

_EMAIL = "admin-acceptance@example.com"
_NAME = "Acceptance Admin"
_ACCEPTANCE_DATABASE = "inroad_api_acceptance"


async def issue_fixture_session() -> str:
    if settings.env != "development" or not settings.admin_enabled:
        raise SystemExit("the admin acceptance fixture is development-only")
    if not settings.database_url.rstrip("/").endswith(f"/{_ACCEPTANCE_DATABASE}"):
        raise SystemExit("the admin acceptance fixture only runs against its disposable database")

    async with async_session_factory() as db:
        owner = await admin_users.get_by_email(db, email=_EMAIL)
        if owner is None:
            owner = await admin_users.create_owner(db, email=_EMAIL, name=_NAME)
        if owner.role != "owner" or owner.status != "active":
            raise SystemExit("the acceptance admin fixture must be an active owner")
        session_id = uuid4()
        token, expires_at = create_admin_session_token(
            admin_user_id=owner.id, session_id=session_id
        )
        await admin_sessions.create(
            db,
            admin_user_id=owner.id,
            expires_at=expires_at,
            user_agent="local acceptance fixture",
            session_id=session_id,
        )
        await db.commit()
    return token


def main() -> None:
    print(asyncio.run(issue_fixture_session()))


if __name__ == "__main__":
    main()
