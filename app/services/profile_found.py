""" "Found for you": reads public details through the signup lookup's own sources
and offers each one. The person adds or refuses; nothing is written without them."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.analytics import Event, capture
from app.core.errors import AppError
from app.core.llm.base import BaseLLMProvider
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.db import profile_lookups as lookups_db
from app.db import profiles as profiles_db
from app.db import users as users_db
from app.models.profile import Profile
from app.models.profile_lookup import ProfileLookup
from app.schemas.onboarding import DraftResume, FoundRow, LinkReadOut
from app.schemas.profile import ProfileOut
from app.schemas.profile_found import (
    FoundDecisionOut,
    FoundItem,
    FoundSuggestion,
    ProfileFoundOut,
)
from app.schemas.resume import EducationEntry, ProjectEntry, WorkHistoryEntry
from app.services import profile as profile_service
from app.services import profile_edits
from app.services.onboarding import link, lookup
from app.services.onboarding.sources import github, portfolio
from app.services.pipeline_runs import stalled, start_run
from app.services.sourcing_client import SourcingClient
from app.utils.places import home_place

logger = logging.getLogger(__name__)

LOOKUP_KIND = "profile_lookup"
LOOKUP_JOB = "profile_lookup_job"
LINK_SOURCE_NAME = "Link you added"
PHOTO_KEY = "photo"
_MAX_DISMISSED = 500
_MAX_ITEMS = 120

_OFF = AppError("lookup_off", "Looking you up is switched off.", status_code=409)
_NOTHING_AT_LINK = AppError(
    "nothing_found_at_link", "We could not read anything new from that page.", status_code=422
)

# Lookup row key: the profile field it fills, the name shown, the field's length limit.
_FIELDS: dict[str, tuple[str, str, int]] = {
    "role": ("headline", "Headline", 200),
    "company": ("company", "Company", 200),
    "location": ("location", "Location", 200),
    "linkedin": ("linkedin_url", "LinkedIn", 500),
    "github": ("github_url", "GitHub", 500),
    "website": ("portfolio_url", "Website", 500),
    "x": ("x_url", "X", 500),
    "about": ("summary", "About you", 5000),
    PHOTO_KEY: ("photo_url", "Photo", 500),
}
# Their own words and picture are never offered a replacement.
_ONLY_WHEN_EMPTY = frozenset({"summary", "photo_url"})


def _plain(value: str | None) -> str:
    """Two ways of writing one link or name compare equal."""
    text = " ".join((value or "").split()).casefold()
    for prefix in ("https://", "http://", "www."):
        text = text.removeprefix(prefix)
    return text.rstrip("/")


def _id(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _current(profile: Profile, column: str) -> str | None:
    if column == "summary":
        return (profile.resume_parsed_json or {}).get("summary") or None
    return getattr(profile, column) or None


def _stored_rows(rows: list[FoundRow]) -> list[dict[str, Any]]:
    """Rows as they are kept. A public page can print a street address, and the
    profile never holds one, so it is cut before anything is stored or offered."""
    kept: list[FoundRow] = []
    for row in rows:
        value = home_place(row.value) if row.key == "location" else row.value
        if value:
            kept.append(row.model_copy(update={"value": value}))
    return lookup.rows_as_json(kept)


def _detail(profile: Profile, row: FoundRow) -> FoundSuggestion | None:
    if row.key not in _FIELDS:
        return None
    column, label, limit = _FIELDS[row.key]
    value = row.value.strip()[:limit]
    current = _current(profile, column)
    if not value or _plain(value) == _plain(current):
        return None
    if current and column in _ONLY_WHEN_EMPTY:
        return None
    # "Berlin" adds nothing to "Berlin, Germany".
    if current and column == "location" and _plain(value.split(",")[0]) in _plain(current):
        return None
    return FoundSuggestion(
        id=_id("detail", column, _plain(value)),
        kind="detail",
        field=column,
        label=label,
        value=value,
        current=current if column != "summary" else None,
        source_name=row.source_name,
        source_url=row.source_url,
    )


def _saved_keys(profile: Profile) -> set[tuple[str, str]]:
    stored = profile.resume_parsed_json or {}
    return (
        {("project", profile_edits.project_key(e)) for e in stored.get("projects") or []}
        | {("experience", profile_edits.job_key(e)) for e in stored.get("work_history") or []}
        | {("education", profile_edits.education_key(e)) for e in stored.get("education") or []}
        | {("skill", profile_edits.text_key(s)) for s in stored.get("skills") or []}
    )


def _item_parts(item: FoundItem) -> tuple[str, str, str | None]:
    """The key that identifies a list entry, and its two lines on screen."""
    entry = item.entry
    if item.kind == "project":
        return profile_edits.project_key(entry), entry.get("name") or "", entry.get("description")
    if item.kind == "experience":
        title = " at ".join(t for t in (entry.get("title"), entry.get("company")) if t)
        dates = " to ".join(d for d in (entry.get("start_date"), entry.get("end_date")) if d)
        return profile_edits.job_key(entry), title, dates or None
    if item.kind == "education":
        line = ", ".join(t for t in (entry.get("degree"), entry.get("institution")) if t)
        return profile_edits.education_key(entry), line, entry.get("field")
    name = entry.get("name") or ""
    return profile_edits.text_key(name), name, None


_LABELS = {"project": "Project", "experience": "Job", "education": "Education", "skill": "Skill"}


def suggestions(
    profile: Profile,
    found: list[dict[str, Any]],
    items: list[dict[str, Any]],
    dismissed: list[str],
) -> list[tuple[FoundSuggestion, FoundItem | None]]:
    """What is still worth offering: not on the profile and not refused."""
    refused = set(dismissed)
    out: list[tuple[FoundSuggestion, FoundItem | None]] = []
    seen: set[str] = set()
    taken: set[str] = set()
    for raw in found:
        suggestion = _detail(profile, FoundRow.model_validate(raw))
        # One value per field: the first source in the list wins.
        if suggestion is None or suggestion.id in refused or suggestion.field in taken:
            continue
        taken.add(suggestion.field or "")
        out.append((suggestion, None))

    saved = _saved_keys(profile)
    for raw in items:
        item = FoundItem.model_validate(raw)
        key, value, detail = _item_parts(item)
        if not value or (item.kind, key) in saved:
            continue
        ident = _id(item.kind, key)
        if ident in refused or ident in seen:
            continue
        seen.add(ident)
        out.append(
            (
                FoundSuggestion(
                    id=ident,
                    kind=item.kind,
                    label=_LABELS[item.kind],
                    value=value,
                    detail=detail,
                    source_name=item.source_name,
                    source_url=item.source_url,
                ),
                item,
            )
        )
    return out


async def _state(db: AsyncSession, row: ProfileLookup | None, *, user_id: UUID) -> str:
    if not settings.onboarding_lookup_enabled:
        return "off"
    if row is None:
        return "never"
    if row.status != "pending":
        return row.status
    run = (
        await pipeline_run_db.get_pipeline_run(db, user_id=user_id, run_id=row.run_id)
        if row.run_id is not None
        else None
    )
    if run is None or run.status == "failed" or stalled(run, now=datetime.now(UTC)):
        return "failed"
    return "pending"


async def _present(
    db: AsyncSession, profile: Profile, row: ProfileLookup | None
) -> ProfileFoundOut:
    return ProfileFoundOut(
        status=await _state(db, row, user_id=profile.user_id),
        checked_at=row.checked_at if row else None,
        suggestions=(
            [s for s, _ in suggestions(profile, row.found, row.items, row.dismissed)] if row else []
        ),
    )


async def get(db: AsyncSession, *, user_id: UUID) -> ProfileFoundOut:
    profile = await profile_service.get_profile(db, user_id=user_id)
    return await _present(db, profile, await lookups_db.get(db, user_id=user_id))


async def refresh(db: AsyncSession, *, user_id: UUID) -> ProfileFoundOut:
    """Starts a lookup unless one is already running."""
    profile = await profile_service.get_profile(db, user_id=user_id)
    if not settings.onboarding_lookup_enabled:
        raise _OFF
    row = await lookups_db.get(db, user_id=user_id)
    if await _state(db, row, user_id=user_id) == "pending":
        return await _present(db, profile, row)

    active = await pipeline_run_db.find_active_run(
        db, user_id=user_id, goal_id=None, kind=LOOKUP_KIND
    )
    if active is not None and stalled(active, now=datetime.now(UTC)):
        # A stuck run still counts as active, so a new one would not start while it is open.
        await pipeline_run_db.mark_finished(
            db,
            run_id=active.id,
            status="failed",
            error="The lookup did not finish.",
            error_code="lookup_stuck",
        )
    await lookups_db.save(db, user_id=user_id, values={"status": "pending", "run_id": None})
    try:
        run = await start_run(
            db, user_id=user_id, kind=LOOKUP_KIND, job_name=LOOKUP_JOB, job_args=(str(user_id),)
        )
    except AppError:
        await lookups_db.save(db, user_id=user_id, values={"status": "failed"})
        raise
    row = await lookups_db.save(db, user_id=user_id, values={"run_id": run.id})
    return await _present(db, profile, row)


def _row(key: str, value: str, source_name: str, url: str) -> FoundRow:
    return FoundRow(
        key=key,
        value=value,
        source="public",
        source_name=source_name,
        source_url=url,
        read_at=datetime.now(UTC),
    )


async def run(
    db: AsyncSession, *, user_id: UUID, run_id: UUID, client: SourcingClient | None
) -> None:
    """The job. The address is read from the user row, never from a request."""
    user = await users_db.get_user_by_id(db, user_id=user_id)
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    if user is None or profile is None:
        return

    # Their own saved site is read along with what the address leads to.
    seed = (
        [_row("website", profile.portfolio_url, "Your profile", profile.portfolio_url)]
        if profile.portfolio_url
        else []
    )
    rows = await lookup.collect(db, email=user.email, run_id=run_id, client=client, rows=seed)

    items: list[FoundItem] = []
    found_github = next((row.value for row in rows if row.key == "github"), None)
    login = _github_login(profile.github_url or found_github)
    if login and settings.onboarding_person_lookup_enabled:
        extras = await lookup.timed_step(
            db,
            run_id,
            "github_projects",
            lambda: _github_extras(login),
            settings.onboarding_lookup_timeout_seconds,
        )
        items = [extra for extra in extras if isinstance(extra, FoundItem)]
        rows += [extra for extra in extras if isinstance(extra, FoundRow)]

    # What the person pasted themselves stays, and still comes first.
    previous = await lookups_db.get(db, user_id=user_id)
    if previous is not None:
        pasted = [
            FoundRow.model_validate(r)
            for r in previous.found
            if r.get("source_name") == LINK_SOURCE_NAME
        ]
        rows = pasted + rows
        items = [
            FoundItem.model_validate(i)
            for i in previous.items
            if i.get("source_name") == LINK_SOURCE_NAME
        ] + items

    await lookups_db.save(
        db,
        user_id=user_id,
        values={
            "status": "ready",
            "found": _stored_rows(rows),
            "items": [item.model_dump(mode="json") for item in items[:_MAX_ITEMS]],
            "checked_at": datetime.now(UTC),
        },
    )
    logger.info("profile lookup finished: %d details, %d entries", len(rows), len(items))


def _github_login(url: str | None) -> str | None:
    kind = portfolio.profile_link(url) if url else None
    return kind[1].rsplit("/", 1)[-1] if kind and kind[0] == "github" else None


async def _github_extras(login: str) -> list[FoundItem | FoundRow]:
    projects, avatar = await github.read_extras(lookup.build_http(), login)
    url = f"https://github.com/{login}"
    out: list[FoundItem | FoundRow] = [
        _item("project", project, github.SOURCE_NAME, project.url or url) for project in projects
    ]
    if avatar and avatar.startswith("https://avatars.githubusercontent.com/"):
        out.append(_row(PHOTO_KEY, avatar, github.SOURCE_NAME, url))
    return out


def _item(
    kind: str,
    entry: ProjectEntry | WorkHistoryEntry | EducationEntry,
    source_name: str,
    source_url: str,
) -> FoundItem:
    return FoundItem(
        kind=kind, entry=entry.model_dump(), source_name=source_name, source_url=source_url
    )


def _resume_items(resume: DraftResume, url: str) -> list[FoundItem]:
    return (
        [_item("experience", job, LINK_SOURCE_NAME, url) for job in resume.work_history]
        + [_item("project", p, LINK_SOURCE_NAME, url) for p in resume.projects]
        + [_item("education", e, LINK_SOURCE_NAME, url) for e in resume.education]
        + [
            FoundItem(
                kind="skill",
                entry={"name": skill},
                source_name=LINK_SOURCE_NAME,
                source_url=url,
            )
            for skill in resume.skills
            if skill.strip()
        ]
    )


def _link_rows(url: str, read: LinkReadOut) -> list[FoundRow]:
    cleaned = url.strip()
    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"
    rows: list[FoundRow] = []
    # A pasted profile link is itself the fact, even for sites we never open.
    if pasted := portfolio.profile_link(cleaned):
        rows.append(_row(pasted[0], pasted[1], LINK_SOURCE_NAME, pasted[1]))
    for row in read.rows:
        if row.value and row.source_url:
            rows.append(_row(row.key, row.value, LINK_SOURCE_NAME, row.source_url))
    if read.about:
        rows.append(_row("about", read.about, LINK_SOURCE_NAME, cleaned))
    return rows


async def add_link(
    db: AsyncSession,
    *,
    user_id: UUID,
    url: str,
    github_http: httpx.AsyncClient,
    web_http: httpx.AsyncClient,
    site_provider: BaseLLMProvider | None,
    resume_provider: BaseLLMProvider | None,
) -> ProfileFoundOut:
    """Reads a page the person pasted, with the same reader signup uses."""
    profile = await profile_service.get_profile(db, user_id=user_id)
    read = await link.read_link(
        url,
        github_http=github_http,
        web_http=web_http,
        site_provider=site_provider,
        resume_provider=resume_provider,
    )
    rows = _link_rows(url, read)
    items = _resume_items(read.resume, url.strip()) if read.resume else []
    login = _github_login(next((r.value for r in rows if r.key == "github"), None))
    if login and url.strip().rstrip("/").casefold().endswith(f"github.com/{login}".casefold()):
        # Labelled as theirs by pasting, so a later lookup keeps them.
        for extra in await _github_extras(login):
            pasted = extra.model_copy(update={"source_name": LINK_SOURCE_NAME})
            (items if isinstance(pasted, FoundItem) else rows).append(pasted)
    if not rows and not items:
        raise _NOTHING_AT_LINK

    row = await lookups_db.get(db, user_id=user_id)
    old_rows = [] if row is None else list(row.found)
    old_items = [] if row is None else list(row.items)
    new_keys = {r.key for r in rows}
    new_items = [i.model_dump(mode="json") for i in items]
    values: dict[str, Any] = {
        "status": "ready",
        "found": _stored_rows(rows) + [r for r in old_rows if r.get("key") not in new_keys],
        "items": (new_items + [i for i in old_items if i not in new_items])[:_MAX_ITEMS],
    }
    # Pasting a link again is asking for it, even if it was refused before.
    offered = suggestions(profile, _stored_rows(rows), new_items, [])
    wanted = {s.id for s, _ in offered}
    if row is not None:
        values["dismissed"] = [i for i in row.dismissed if i not in wanted]
    return await _present(db, profile, await lookups_db.save(db, user_id=user_id, values=values))


async def decide(
    db: AsyncSession, *, user_id: UUID, accept: list[str], dismiss: list[str]
) -> FoundDecisionOut:
    """Adds the accepted details and remembers the refused ones. An id that is no
    longer offered is ignored, so sending the same decision twice changes nothing."""
    profile = await profile_service.get_profile(db, user_id=user_id)
    row = await lookups_db.get(db, user_id=user_id)
    if row is not None:
        wanted = set(accept)
        offered = suggestions(profile, row.found, row.items, row.dismissed)
        chosen = [(s, item) for s, item in offered if s.id in wanted]
        columns: dict[str, str | None] = {
            s.field: s.value for s, _ in chosen if s.field and s.field != "summary"
        }
        entries = [item for _, item in chosen if item is not None]
        changes = profile_edits.ListChanges(
            summary=next((s.value for s, _ in chosen if s.field == "summary"), None),
            add_projects=[
                ProjectEntry.model_validate(i.entry) for i in entries if i.kind == "project"
            ],
            add_experience=[
                WorkHistoryEntry.model_validate(i.entry) for i in entries if i.kind == "experience"
            ],
            add_education=[
                EducationEntry.model_validate(i.entry) for i in entries if i.kind == "education"
            ],
            add_skills=[i.entry.get("name") or "" for i in entries if i.kind == "skill"],
        )
        profile = await profile_edits.apply(db, user_id=user_id, columns=columns, lists=changes)
        if chosen:
            capture(Event.profile_updated, user_id=user_id)
        if dismiss:
            refused = list(dict.fromkeys([*row.dismissed, *dismiss]))[-_MAX_DISMISSED:]
            row = await lookups_db.save(db, user_id=user_id, values={"dismissed": refused})
    return FoundDecisionOut(
        profile=ProfileOut.from_profile(profile), found=await _present(db, profile, row)
    )
