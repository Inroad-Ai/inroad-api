"""Copies one real user's matching fields into the gitignored private/ folder,
so their profile runs in the eval set. Reads DATABASE_URL like the app; point
it at the database that holds the user. Identity fields are never copied.

    DATABASE_URL=... uv run python -m evals.matching.export_profile \\
        --email someone@example.com --id my-profile"""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import UTC, datetime

from app.db import users as users_db
from app.db.session import async_session_factory
from app.services.profile import get_profile
from evals.matching.eval_set import PRIVATE, EvalProfile


async def export(email: str, profile_id: str) -> EvalProfile:
    async with async_session_factory() as db:
        user = await users_db.get_user_by_email(db, email=email)
        if user is None:
            raise SystemExit(f"no user with that email in this database: {email}")
        profile = await get_profile(db, user_id=user.id)
    parsed = profile.resume_parsed_json or {}
    return EvalProfile(
        id=profile_id,
        case=f"Real profile, copied {datetime.now(UTC):%Y-%m-%d}.",
        location=profile.location or "",
        work_preference=profile.work_preference,
        target_roles=profile.target_roles,
        skills=parsed.get("skills") or [],
        work_history=parsed.get("work_history") or [],
        projects=parsed.get("projects") or [],
        summary=parsed.get("summary"),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--email", required=True)
    parser.add_argument("--id", required=True, help="eval profile id, e.g. my-profile")
    args = parser.parse_args()

    profile = asyncio.run(export(args.email, args.id))
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    path = PRIVATE / f"{profile.id}.json"
    path.write_text(profile.model_dump_json(indent=2, exclude_none=True) + "\n")
    os.chmod(path, 0o600)
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
