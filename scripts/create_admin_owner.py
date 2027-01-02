"""Provision the first admin owner outside every public HTTP route.

Run only after migrating the intended database:
    uv run python -m scripts.create_admin_owner --email owner@example.com --name "Owner Name"
"""

from __future__ import annotations

import argparse
import asyncio

from app.db.admin import admin_users
from app.db.session import async_session_factory
from app.services.admin.auth import normalize_admin_email


async def create_owner(email: str, name: str) -> None:
    normalized = normalize_admin_email(email)
    async with async_session_factory() as db:
        existing = await admin_users.get_by_email(db, email=normalized)
        if existing is not None:
            raise SystemExit(
                f"admin already exists with role={existing.role} status={existing.status}"
            )
        owner = await admin_users.create_owner(db, email=normalized, name=name.strip())
        await db.commit()
    print(f"created active owner: {owner.email}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Create Introlee's first admin owner")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    if not args.name.strip():
        parser.error("--name cannot be blank")
    asyncio.run(create_owner(args.email, args.name))


if __name__ == "__main__":
    main()
