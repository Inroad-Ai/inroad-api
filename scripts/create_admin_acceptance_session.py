"""Create a disposable browser-session fixture for the local acceptance profile.

This is deliberately not an HTTP endpoint and refuses every non-development
environment.  The local launcher calls it only for the disposable acceptance
database, then stores its output in a mode-600 state file for Playwright.
"""

from __future__ import annotations

import argparse
import asyncio
from uuid import uuid4

from app.core.admin_security import create_admin_session_token
from app.core.settings import settings
from app.db.admin import admin_sessions, admin_users
from app.db.session import async_session_factory

_IDENTITIES = {
    "owner": ("admin-acceptance@example.com", "Acceptance Admin", "owner"),
    "viewer": ("admin-viewer-acceptance@example.com", "Acceptance Viewer", "viewer"),
}
_ACCEPTANCE_DATABASE = "inroad_api_acceptance"


async def issue_fixture_session(identity: str) -> str:
    if settings.env != "development" or not settings.admin_enabled:
        raise SystemExit("the admin acceptance fixture is development-only")
    if not settings.database_url.rstrip("/").endswith(f"/{_ACCEPTANCE_DATABASE}"):
        raise SystemExit("the admin acceptance fixture only runs against its disposable database")

    email, name, expected_role = _IDENTITIES[identity]
    async with async_session_factory() as db:
        admin = await admin_users.get_by_email(db, email=email)
        if admin is None and identity == "viewer":
            owner = await admin_users.get_by_email(db, email=_IDENTITIES["owner"][0])
            if owner is None or owner.role != "owner" or owner.status != "active":
                raise SystemExit("seed the active acceptance owner before the viewer")
            admin = await admin_users.create(
                db,
                email=email,
                name=name,
                role=expected_role,
                created_by=owner.id,
            )
        if admin is None:
            raise SystemExit("seed the acceptance owner with create_admin_owner.py first")
        if admin.role != expected_role or admin.status != "active":
            raise SystemExit(f"the acceptance {identity} fixture must be an active {expected_role}")
        session_id = uuid4()
        token, expires_at = create_admin_session_token(
            admin_user_id=admin.id, session_id=session_id
        )
        await admin_sessions.create(
            db,
            admin_user_id=admin.id,
            expires_at=expires_at,
            user_agent="local acceptance fixture",
            session_id=session_id,
        )
        await db.commit()
    return token


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Issue a local browser session for a fixed acceptance identity"
    )
    parser.add_argument("--identity", choices=tuple(_IDENTITIES), default="owner")
    args = parser.parse_args()
    print(asyncio.run(issue_fixture_session(args.identity)))


if __name__ == "__main__":
    main()
