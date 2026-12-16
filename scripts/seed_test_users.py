"""Fill a NON-production database with test users for onboarding.

Creates, all already email-verified and never emailed:
  - 5 onboarded users per journey (job_seeker, founder, explore, meet_people)
  - 5 users left at each onboarding stage, from "no draft" to "profile, no goal"
  - optionally, real consented addresses from a CSV, not onboarded, with the
    public lookup started so it runs for real

Addresses are plus aliases of --email-base (you+js1@gmail.com), so all mail
reaches one inbox. The password comes from INROAD_SEED_PASSWORD and is never
printed or written anywhere. Running it twice creates nothing new: users that
exist are skipped. --reset deletes only the seed aliases and the addresses in
the extra file, then recreates them.

First searches are not started unless --runs is passed.

Run on AWS, on the staging API host or task, with the same DATABASE_URL and
REDIS_URL as the API. Run it only against staging, never production:

  INROAD_SEED_PASSWORD=... uv run python -m scripts.seed_test_users \\
    --email-base you@gmail.com --yes [--extra-users consented.csv] [--reset]

The extra CSV has the columns email,first_name,last_name. Never commit it.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import re
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.core.settings import settings
from app.db import users as users_db
from app.schemas.onboarding import (
    ConfirmedAnswers,
    OnboardingCompleteIn,
    OnboardingDraftIn,
    UnderstandFields,
)
from app.schemas.profile import ProfileUpsert, WorkPreferenceOption
from app.services import profile as profile_service
from app.services.onboarding import complete as onboarding_complete
from app.services.onboarding import drafts

PASSWORD_ENV = "INROAD_SEED_PASSWORD"
STAGE_TAG = "st"
JOURNEY_TAGS = {"job_seeker": "js", "founder": "fo", "explore": "ex", "meet_people": "mp"}

# first name, last name, goal sentence, journey details
_PEOPLE: dict[str, list[tuple[str, str, str, dict[str, str]]]] = {
    "job_seeker": [
        ("Amina", "Khan", "Find a backend role at a product company", {}),
        ("Daniel", "Reyes", "Move into data engineering", {}),
        ("Priya", "Nair", "Find my next frontend role", {}),
        ("Lucas", "Meyer", "Land a platform engineering job", {}),
        ("Sofia", "Rossi", "Find a product design role", {}),
    ],
    "founder": [
        ("Omar", "Haddad", "Find customers for my invoicing tool", {}),
        ("Hannah", "Weiss", "Find pilot customers for my scheduling app", {}),
        ("Kenji", "Ito", "Find partners for my logistics software", {}),
        ("Grace", "Okafor", "Find customers for my payments product", {}),
        ("Mateo", "Silva", "Find early users for my study app", {}),
    ],
    "explore": [
        ("Nora", "Lindqvist", "Understand climate tech", {"industry": "Climate tech"}),
        ("Ravi", "Menon", "Understand healthcare software", {"industry": "Healthcare software"}),
        ("Elena", "Petrova", "Understand fintech", {"industry": "Fintech"}),
        ("Tariq", "Aziz", "Understand logistics", {"industry": "Logistics"}),
        ("Maya", "Cohen", "Understand education technology", {"industry": "Education"}),
    ],
    "meet_people": [
        ("Liam", "Walsh", "Meet climate founders", {"who": "Climate founders", "why": "To learn"}),
        (
            "Zara",
            "Ahmed",
            "Meet hiring managers",
            {"who": "Design hiring managers", "why": "Advice"},
        ),
        (
            "Felix",
            "Braun",
            "Meet fintech operators",
            {"who": "Fintech operators", "why": "Advisers"},
        ),
        ("Ines", "Duarte", "Meet product leaders", {"who": "Product leaders", "why": "A mentor"}),
        ("Noah", "Fischer", "Meet open source maintainers", {"who": "Open source maintainers"}),
    ],
}

_JOB_ROLES = {
    "Amina": "Backend Engineer",
    "Daniel": "Data Engineer",
    "Priya": "Frontend Engineer",
    "Lucas": "Platform Engineer",
    "Sofia": "Product Designer",
}

_STAGES = [
    ("Iris", "Novak", "stage 1: step 1, no draft"),
    ("Jonas", "Berg", "stage 2: step 2, name"),
    ("Leila", "Farouk", "stage 3: step 2, about and goal"),
    ("Marco", "Bianchi", "stage 4: step 4, confirmed answers"),
    ("Tessa", "Brown", "stage 5: profile, no goal"),
]

ExtraUser = tuple[str, str, str]


class SeedError(Exception):
    """A refusal or bad input, shown to the person running the script."""


@dataclass
class Row:
    email: str
    kind: str
    result: str


def alias(email_base: str, tag: str, number: int) -> str:
    local, _, domain = email_base.partition("@")
    return f"{local}+{tag}{number}@{domain}"


def seed_pattern(email_base: str) -> re.Pattern[str]:
    local, _, domain = email_base.partition("@")
    tags = "|".join([*JOURNEY_TAGS.values(), STAGE_TAG])
    return re.compile(rf"^{re.escape(local)}\+({tags})\d+@{re.escape(domain)}$")


def check_safe(*, env: str, yes: bool, password: str | None, email_base: str) -> str:
    if env.strip().lower() in {"production", "prod"}:
        raise SeedError("Refusing to run when ENV is production.")
    if not yes:
        raise SeedError("Pass --yes to confirm this is a non-production database.")
    if not password:
        raise SeedError(f"Set {PASSWORD_ENV} to the password for the test users.")
    if email_base.count("@") != 1 or email_base.startswith("@") or email_base.endswith("@"):
        raise SeedError("--email-base must look like you@example.com.")
    return password


def read_extra(path: Path) -> list[ExtraUser]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        wanted = {"email", "first_name", "last_name"}
        if not reader.fieldnames or not wanted <= set(reader.fieldnames):
            raise SeedError("The extra file needs the columns email,first_name,last_name.")
        return [
            (
                r["email"].strip().lower(),
                (r["first_name"] or "").strip(),
                (r["last_name"] or "").strip(),
            )
            for r in reader
            if (r["email"] or "").strip()
        ]


async def _create(db: AsyncSession, email: str, password_hash: str) -> UUID:
    user = await users_db.create_user(
        db, email=email, hashed_password=password_hash, email_verified=True
    )
    return user.id


def _profile(email: str, first: str, last: str, roles: list[str]) -> ProfileUpsert:
    return ProfileUpsert(
        first_name=first,
        last_name=last,
        email=email,
        work_preference=[WorkPreferenceOption.remote],
        target_roles=roles,
    )


async def _seed_onboarded(
    db: AsyncSession, *, email_base: str, password_hash: str, runs: bool
) -> list[Row]:
    rows: list[Row] = []
    for journey, people in _PEOPLE.items():
        for number, (first, last, title, intent) in enumerate(people, start=1):
            email = alias(email_base, JOURNEY_TAGS[journey], number)
            if await users_db.get_user_by_email(db, email=email):
                rows.append(Row(email, journey, "skipped, exists"))
                continue
            user_id = await _create(db, email, password_hash)
            roles = [_JOB_ROLES[first]] if journey == "job_seeker" else []
            await onboarding_complete.complete(
                db,
                user_id=user_id,
                body=OnboardingCompleteIn.model_validate(
                    {
                        "journey": journey,
                        "profile": _profile(email, first, last, roles),
                        "title": title,
                        "intent": intent,
                    }
                ),
                start_search=runs,
            )
            rows.append(Row(email, journey, "profile, goal" + (", search" if runs else "")))
    return rows


async def _save_stage_draft(db: AsyncSession, user_id: UUID, number: int, name: str) -> None:
    about = f"I am {name}, a software engineer in Lisbon with five years of experience."
    goal = "Find my next role"
    if number == 2:
        body = OnboardingDraftIn(step=2, name=name)
    elif number == 3:
        body = OnboardingDraftIn(step=2, name=name, about=about, goal=goal)
    else:
        confirmed = ConfirmedAnswers(
            fields=UnderstandFields(
                target_roles=["Software Engineer"],
                work_preference=[WorkPreferenceOption.remote],
                regions=[],
                location="Lisbon",
                years_experience=5,
                skills=["Python"],
            )
        )
        body = OnboardingDraftIn(
            step=4, name=name, about=about, goal=goal, journey="job_seeker", confirmed=confirmed
        )
    await drafts.save_draft(db, user_id=user_id, body=body)


async def _seed_stages(db: AsyncSession, *, email_base: str, password_hash: str) -> list[Row]:
    rows: list[Row] = []
    for number, (first, last, label) in enumerate(_STAGES, start=1):
        email = alias(email_base, STAGE_TAG, number)
        if await users_db.get_user_by_email(db, email=email):
            rows.append(Row(email, label, "skipped, exists"))
            continue
        user_id = await _create(db, email, password_hash)
        result = "user"
        if number in (2, 3, 4):
            await _save_stage_draft(db, user_id, number, f"{first} {last}")
            result = "user, draft"
        elif number == 5:
            data = _profile(email, first, last, ["Software Engineer"])
            await profile_service.save_profile(db, user_id=user_id, data=data)
            result = "user, profile"
        rows.append(Row(email, label, result))
    return rows


async def _seed_extra(db: AsyncSession, *, extra: list[ExtraUser], password_hash: str) -> list[Row]:
    rows: list[Row] = []
    for email, first, last in extra:
        if await users_db.get_user_by_email(db, email=email):
            rows.append(Row(email, "extra", "skipped, exists"))
            continue
        user_id = await _create(db, email, password_hash)
        await drafts.start_lookup(db, user_id=user_id, google_name=f"{first} {last}".strip())
        rows.append(Row(email, "extra", "user, lookup started"))
    return rows


async def _reset(db: AsyncSession, *, email_base: str, extra: list[ExtraUser]) -> list[Row]:
    local, _, domain = email_base.partition("@")
    pattern = seed_pattern(email_base)
    found = await users_db.list_users_by_email_affixes(db, prefix=f"{local}+", suffix=f"@{domain}")
    doomed = {u.id: u.email for u in found if pattern.match(u.email)}
    for email, _first, _last in extra:
        user = await users_db.get_user_by_email(db, email=email)
        if user is not None:
            doomed[user.id] = user.email
    for user_id in doomed:
        await users_db.delete_user(db, user_id=user_id)
    return [Row(email, "reset", "deleted") for email in doomed.values()]


async def seed(
    db: AsyncSession,
    *,
    email_base: str,
    password: str,
    runs: bool = False,
    extra: list[ExtraUser] | None = None,
    reset: bool = False,
) -> list[Row]:
    email_base = email_base.strip().lower()
    extra = extra or []
    password_hash = hash_password(password)
    rows = await _reset(db, email_base=email_base, extra=extra) if reset else []
    rows += await _seed_onboarded(db, email_base=email_base, password_hash=password_hash, runs=runs)
    rows += await _seed_stages(db, email_base=email_base, password_hash=password_hash)
    rows += await _seed_extra(db, extra=extra, password_hash=password_hash)
    return rows


def render(rows: list[Row]) -> str:
    fields = ("email", "kind", "result")
    table = [Row("email", "journey or stage", "created"), *rows]
    widths = [max(len(getattr(r, f)) for r in table) for f in fields]
    lines = [
        "  ".join(getattr(r, f).ljust(w) for f, w in zip(fields, widths, strict=True))
        for r in table
    ]
    lines.insert(1, "  ".join("-" * w for w in widths))
    return "\n".join(lines)


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed onboarding test users (non-production).")
    parser.add_argument("--email-base", required=True, help="you@gmail.com")
    parser.add_argument("--yes", action="store_true", help="confirm a non-production database")
    parser.add_argument("--extra-users", type=Path, help="CSV: email,first_name,last_name")
    parser.add_argument("--reset", action="store_true", help="delete seed users first")
    parser.add_argument(
        "--runs", action=argparse.BooleanOptionalAction, default=False, help="start first searches"
    )
    return parser.parse_args(argv)


async def _run(args: argparse.Namespace, password: str, extra: list[ExtraUser]) -> None:
    from app.db.session import async_session_factory, engine

    try:
        async with async_session_factory() as db:
            rows = await seed(
                db,
                email_base=args.email_base,
                password=password,
                runs=args.runs,
                extra=extra,
                reset=args.reset,
            )
        print(render(rows))
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    try:
        password = check_safe(
            env=settings.env,
            yes=args.yes,
            password=os.environ.get(PASSWORD_ENV),
            email_base=args.email_base,
        )
        extra = read_extra(args.extra_users) if args.extra_users else []
    except SeedError as exc:
        print(f"error: {exc}")
        return 1
    asyncio.run(_run(args, password, extra))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
