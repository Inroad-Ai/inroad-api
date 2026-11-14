from __future__ import annotations

import re
from collections.abc import Iterable

from app.core.career_arc_limits import ROLE_DETAIL_FIELDS, STORY_TEXT_FIELDS, WORKING_STYLE_KEYS
from app.schemas.career_arc import (
    CareerArcExtraction,
    RecognitionContent,
    RoleContent,
    StoryContent,
    StrengthContent,
    WorkingStyle,
)

_STORY_PREFIX = re.compile(r"^story\s*\d+\s*[:.\-]?\s*", re.IGNORECASE)


def merge_extractions(extractions: list[CareerArcExtraction]) -> CareerArcExtraction:
    """Sections in document order become one extraction. A role named in an
    earlier section absorbs later sections that name it again, and a section
    that names no role continues the last one. Sections overlap, so the same
    story can arrive twice: the fuller copy wins."""
    roles: list[RoleContent] = []
    for extraction in extractions:
        for role in extraction.roles:
            _add_role(roles, role)
    return CareerArcExtraction(
        story=_first(extraction.story for extraction in extractions),
        looking_for=_first(extraction.looking_for for extraction in extractions),
        themes=_union(item for extraction in extractions for item in extraction.themes),
        principles=_union(item for extraction in extractions for item in extraction.principles),
        skills=_union(item for extraction in extractions for item in extraction.skills),
        not_looking_for=_first(extraction.not_looking_for for extraction in extractions),
        working_style=WorkingStyle(
            **{
                key: _first(getattr(extraction.working_style, key) for extraction in extractions)
                for key in WORKING_STYLE_KEYS
            }
        ),
        recognition=_merge_recognition(
            [item for extraction in extractions for item in extraction.recognition]
        ),
        strengths=_merge_strengths(
            [item for extraction in extractions for item in extraction.strengths]
        ),
        roles=roles,
    )


def _add_role(roles: list[RoleContent], incoming: RoleContent) -> None:
    target = _find_role(roles, incoming)
    if target is None:
        fresh = incoming.model_copy(update={"stories": []})
        roles.append(fresh)
        target = fresh
    else:
        _fill_role(target, incoming)
    for story in incoming.stories:
        _add_story(target.stories, story)


def _find_role(roles: list[RoleContent], incoming: RoleContent) -> RoleContent | None:
    if not incoming.organization and not incoming.role:
        return roles[-1] if roles else None
    if not incoming.organization:
        return None
    for role in roles:
        if _norm(role.organization) != _norm(incoming.organization):
            continue
        if not incoming.role or not role.role or _norm(incoming.role) == _norm(role.role):
            return role
    return None


def _fill_role(target: RoleContent, incoming: RoleContent) -> None:
    for name in (
        "organization",
        "role",
        "start_date",
        "end_date",
        "status",
        "ownership",
        "team_size",
        *ROLE_DETAIL_FIELDS,
    ):
        if not getattr(target, name) and getattr(incoming, name):
            setattr(target, name, getattr(incoming, name))
    target.is_current = target.is_current or incoming.is_current
    target.overview = _longer(target.overview, incoming.overview)
    target.stack = _union([*target.stack, *incoming.stack])
    target.links = _union([*target.links, *incoming.links])


def _add_story(stories: list[StoryContent], incoming: StoryContent) -> None:
    key = _norm_title(incoming.title)
    for index, existing in enumerate(stories):
        if _norm_title(existing.title) == key:
            stories[index] = _merge_story(existing, incoming)
            return
    stories.append(incoming.model_copy(deep=True))


def _merge_story(first: StoryContent, second: StoryContent) -> StoryContent:
    fields = {
        name: _longer(getattr(first, name), getattr(second, name)) for name in STORY_TEXT_FIELDS
    }
    return first.model_copy(
        update={
            **fields,
            "title": _longer(first.title, second.title) or first.title,
            "skills": _union([*first.skills, *second.skills]),
            "links": _union([*first.links, *second.links]),
        }
    )


def _merge_recognition(items: list[RecognitionContent]) -> list[RecognitionContent]:
    merged: dict[str, RecognitionContent] = {}
    for item in items:
        merged.setdefault(_norm(item.title), item)
    return list(merged.values())


def _merge_strengths(items: list[StrengthContent]) -> list[StrengthContent]:
    merged: dict[str, StrengthContent] = {}
    for item in items:
        key = _norm(item.skill)
        existing = merged.get(key)
        if existing is None:
            merged[key] = item.model_copy(deep=True)
            continue
        existing.how_it_shows = _longer(existing.how_it_shows, item.how_it_shows)
        existing.evidence_titles = _union([*existing.evidence_titles, *item.evidence_titles])
    return list(merged.values())


def _longer(first: str | None, second: str | None) -> str | None:
    return second if len((second or "").strip()) > len((first or "").strip()) else first


def _first(values: Iterable[str | None]) -> str | None:
    return next((value.strip() for value in values if value and value.strip()), None)


def _union(values: Iterable[str]) -> list[str]:
    seen: dict[str, str] = {}
    for value in values:
        cleaned = value.strip()
        if cleaned:
            seen.setdefault(cleaned.lower(), cleaned)
    return list(seen.values())


def _norm(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


def _norm_title(title: str) -> str:
    return _norm(_STORY_PREFIX.sub("", title.strip()))
