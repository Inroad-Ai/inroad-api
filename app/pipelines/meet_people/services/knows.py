"""The saved profile as facts with their origin, and forgetting one of them
through the profile service.

The profile saves no origin for its own fields: the user saved them, so they
are under "told". Only a career story says it came from an upload."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.analytics import Event, capture
from app.core.errors import AppError
from app.db import profiles as profiles_db
from app.models.profile import Profile
from app.pipelines.meet_people.schemas.knows import KnownItem, Knows
from app.pipelines.meet_people.services import guesses
from app.schemas.profile import ProfileOut, ProfileUpsert
from app.services import profile as profile_service

YOURS = "Your profile"
UPLOADED = "Your upload"
CONFIRMED = "You said this is true"
_REQUIRED = ("first_name", "last_name", "email", "name")
_CANNOT = AppError("fact_required", "Your name and email cannot be forgotten.", status_code=422)
# 409 and not 404: the web reads a 404 as "this action does not exist".
_CHANGED = AppError("fact_changed", "This is no longer here. Reload the page.", status_code=409)
_TEXTS = {
    "headline": "Your headline: {}",
    "company": "Your company: {}",
    "location": "You are in {}.",
    "summary": "{}",
    "linkedin_url": "Your LinkedIn page: {}",
    "github_url": "Your GitHub page: {}",
    "portfolio_url": "Your website: {}",
    "x_url": "Your X page: {}",
}
_LISTS = {"target_roles": "Roles you look for: {}", "skills": "Your skills: {}"}
# Profile list field -> (id prefix, the keys that name an entry).
_ENTRIES = {
    "work_history": ("work", ("title", "company")),
    "education": ("education", ("degree", "field", "institution")),
    "projects": ("project", ("name", "company")),
    "certificates": ("certificate", ("name", "issuer")),
    "languages": ("language", ("language", "proficiency")),
}
# What the search or the writer uses, and what to ask when it is empty.
_QUESTIONS = {
    "location": ("Which city are you in?", "Used to find people near you"),
    "summary": ("What do you do, in a few lines?", "Used to write your messages"),
    "skills": ("What are your skills?", "Used to find what you share"),
    "work_history": ("Where have you worked?", "Used to find what you share"),
    "education": ("Where did you study?", "Used to find what you share"),
}


@dataclass(frozen=True)
class _Saved:
    item: KnownItem
    field: str
    read: bool = False


def _entry_id(prefix: str, entry: dict[str, Any]) -> str:
    """Names the entry by its content, so a stale page cannot forget another."""
    digest = hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()
    return f"{prefix}:{digest[:10]}"


def _web_link(value: object) -> str | None:
    text = str(value or "")
    return text if text.startswith(("https://", "http://")) else None


def _saved_facts(profile: Profile) -> Iterator[_Saved]:
    data = ProfileOut.from_profile(profile)
    for name, sentence in _TEXTS.items():
        if value := getattr(data, name):
            link = _web_link(value) if name.endswith("_url") else None
            item = KnownItem(id=name, text=sentence.format(value), source=YOURS, link=link)
            yield _Saved(item, name)
    for name, sentence in _LISTS.items():
        if values := getattr(data, name):
            text = sentence.format(", ".join(values))
            yield _Saved(KnownItem(id=name, text=text, source=YOURS), name)
    if data.stated_years is not None:
        when = profile.stated_years_at.date() if profile.stated_years_at else None
        text = f"Years of experience: {data.stated_years:g}"
        yield _Saved(
            KnownItem(id="stated_years", text=text, source=YOURS, date=when), "stated_years"
        )
    for name, (prefix, keys) in _ENTRIES.items():
        for entry in getattr(data, name):
            values = entry.model_dump()
            if label := ", ".join(str(values[k]) for k in keys if values.get(k)):
                link = _web_link(values.get("url") or values.get("credential_url"))
                item = KnownItem(id=_entry_id(prefix, values), text=label, source=YOURS, link=link)
                yield _Saved(item, name)
    arc = data.career_arc
    if arc is None:
        return
    if arc.story:
        yield _Saved(KnownItem(id="story", text=arc.story, source=YOURS), "story")
    for role in arc.roles:
        for story in role.stories:
            # "drafted" was written by a model: not something the user told us.
            if story.source == "drafted":
                continue
            uploaded = story.source == "uploaded"
            text = ", ".join(filter(None, [story.title, role.organization]))
            item = KnownItem(
                id=f"story:{story.id}",
                text=text,
                source=UPLOADED if uploaded else YOURS,
                link=next(filter(None, map(_web_link, story.links)), None),
            )
            yield _Saved(item, "story_item", read=uploaded)


async def read(db: AsyncSession, *, user_id: UUID) -> Knows:
    profile = await profiles_db.get_profile_by_user_id(db, user_id=user_id)
    saved = list(_saved_facts(profile)) if profile else []
    have = {s.field for s in saved}
    answered = await guesses.answers(db, user_id=user_id)
    confirmed = [
        KnownItem(id=f"guess:{key}", text=a["text"], source=CONFIRMED, date=a["date"])
        for key, a in answered.items()
        if a["answer"] == "true"
    ]
    return Knows(
        told=[s.item for s in saved if not s.read] + confirmed,
        read=[s.item for s in saved if s.read],
        guesses=[
            KnownItem(id=key, text=text, source=guesses.WRITTEN_TO)
            for key, text in (await guesses.counted(db, user_id=user_id)).items()
            if key not in answered
        ],
        questions=[
            KnownItem(id=name, text=text, source=why)
            for name, (text, why) in _QUESTIONS.items()
            if name not in have
        ],
    )


async def answer_guess(db: AsyncSession, *, user_id: UUID, guess_id: str, answer: str) -> Knows:
    stored = await guesses.answers(db, user_id=user_id)
    found = await guesses.counted(db, user_id=user_id)
    if guess_id not in found and guess_id not in stored:
        raise _CHANGED
    text = found.get(guess_id) or stored[guess_id]["text"]
    stored[guess_id] = {
        "answer": answer,
        "text": text,
        "date": datetime.now(UTC).date().isoformat(),
    }
    await guesses.keep(db, user_id=user_id, stored=stored)
    return await read(db, user_id=user_id)


def _without(profile: Profile, fact: _Saved) -> ProfileUpsert:
    """The saved profile with that one part cleared."""
    data = ProfileOut.from_profile(profile)
    # The form's own columns are always written, so they go back as they are.
    values: dict[str, Any] = {
        name: getattr(data, name)
        for name in (
            "first_name",
            "last_name",
            "email",
            "phone",
            "location",
            "linkedin_url",
            "github_url",
            "portfolio_url",
            "x_url",
            "work_preference",
            "regions",
            "target_roles",
        )
    }
    name = fact.field
    if name in _ENTRIES:
        prefix = _ENTRIES[name][0]
        values[name] = [
            e for e in getattr(data, name) if _entry_id(prefix, e.model_dump()) != fact.item.id
        ]
    elif name in ("story", "story_item"):
        arc = data.career_arc
        if name == "story":
            arc.story = None
        else:
            gone = fact.item.id.partition(":")[2]
            for role in arc.roles:
                role.stories = [s for s in role.stories if str(s.id) != gone]
            for strength in arc.strengths:
                strength.evidence = [i for i in strength.evidence if str(i) != gone]
        values["career_arc"] = arc
    elif name in ("skills", "target_roles"):
        values[name] = []
    else:
        values[name] = None
    return ProfileUpsert(**values)


async def forget(db: AsyncSession, *, user_id: UUID, fact_id: str) -> Knows:
    if fact_id in _REQUIRED:
        raise _CANNOT
    if fact_id.startswith("guess:"):
        # Forgetting a confirmed guess also keeps it from being guessed again.
        return await answer_guess(
            db, user_id=user_id, guess_id=fact_id.removeprefix("guess:"), answer="wrong"
        )
    profile = await profile_service.get_profile(db, user_id=user_id)
    fact = next((s for s in _saved_facts(profile) if s.item.id == fact_id), None)
    if fact is None:
        raise _CHANGED
    await profile_service.save_profile(db, user_id=user_id, data=_without(profile, fact))
    capture(Event.profile_updated, user_id=user_id)
    return await read(db, user_id=user_id)
