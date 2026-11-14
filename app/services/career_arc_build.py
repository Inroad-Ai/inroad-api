from __future__ import annotations

import re
import uuid
from typing import Any

from app.core.career_arc_limits import (
    DETAIL_MAX,
    HOW_IT_SHOWS_MAX,
    INTRO_MAX,
    LINK_MAX,
    LONG_FIELD_MAX,
    LOOKING_FOR_MAX,
    MAX_EVIDENCE,
    MAX_LINKS,
    MAX_PRINCIPLES,
    MAX_RECOGNITION,
    MAX_ROLES,
    MAX_SKILLS,
    MAX_STACK,
    MAX_STORIES_PER_ROLE,
    MAX_STORIES_TOTAL,
    MAX_STORY_SKILLS,
    MAX_STRENGTHS,
    MAX_TEAM_SIZE,
    MAX_THEMES,
    NOT_LOOKING_FOR_MAX,
    OVERVIEW_MAX,
    PRIVATE_BY_DEFAULT_KINDS,
    RECOGNITION_FIELD_MAX,
    ROLE_DETAIL_FIELDS,
    ROLE_SHORT_FIELDS,
    SHORT_FIELD_MAX,
    SKILL_MAX,
    STATEMENT_MAX,
    STORY_TEXT_FIELDS,
    STRENGTH_SKILL_MAX,
    TITLE_MAX,
    WORKING_STYLE_KEYS,
    WORKING_STYLE_MAX,
)
from app.schemas.career_arc import (
    CareerArcDocument,
    CareerArcExtraction,
    CareerArcRecognition,
    CareerArcRole,
    CareerArcStory,
    CareerArcStrength,
    ParseWarning,
    RoleContent,
    StoryContent,
    WorkingStyle,
)


def build_document(
    merged: CareerArcExtraction,
) -> tuple[CareerArcDocument, list[ParseWarning]]:
    """Gives the merged sections ids and brings every field inside its limit.
    Anything cut is reported, so nothing is lost silently."""
    warnings: list[ParseWarning] = []
    roles: list[CareerArcRole] = []
    stories_left = MAX_STORIES_TOTAL
    dropped_stories = 0

    for content in merged.roles[:MAX_ROLES]:
        role_id = uuid.uuid4()
        fields, trimmed = _role_fields(content)
        warnings.extend(
            ParseWarning(item_id=role_id, field=name, reason="trimmed") for name in trimmed
        )
        stories: list[CareerArcStory] = []
        usable = [story for story in content.stories if story.title.strip()]
        for story in usable:
            if len(stories) >= MAX_STORIES_PER_ROLE or stories_left <= 0:
                dropped_stories += 1
                continue
            story_id = uuid.uuid4()
            story_fields, story_trimmed = _story_fields(story)
            warnings.extend(
                ParseWarning(item_id=story_id, field=name, reason="trimmed")
                for name in story_trimmed
            )
            stories.append(
                CareerArcStory(
                    id=story_id,
                    source="uploaded",
                    use_in_outreach=content.kind not in PRIVATE_BY_DEFAULT_KINDS,
                    **story_fields,
                )
            )
            stories_left -= 1
        roles.append(CareerArcRole(id=role_id, stories=stories, **fields))

    dropped_roles = len(merged.roles) - len(roles)
    if dropped_roles:
        warnings.append(ParseWarning(reason="roles_dropped", value=str(dropped_roles)))
    if dropped_stories:
        warnings.append(ParseWarning(reason="stories_dropped", value=str(dropped_stories)))

    story, story_cut = _clip(merged.story, INTRO_MAX)
    looking_for, looking_cut = _clip(merged.looking_for, LOOKING_FOR_MAX)
    warnings.extend(
        ParseWarning(field=name, reason="trimmed")
        for name, cut in (("story", story_cut), ("looking_for", looking_cut))
        if cut
    )
    not_looking_for, not_looking_cut = _clip(merged.not_looking_for, NOT_LOOKING_FOR_MAX)
    if not_looking_cut:
        warnings.append(ParseWarning(field="not_looking_for", reason="trimmed"))
    strengths, dropped_strengths = _strengths(merged, roles)
    if dropped_strengths:
        warnings.append(ParseWarning(reason="strengths_dropped", value=str(dropped_strengths)))
    document = CareerArcDocument(
        story=story,
        looking_for=looking_for,
        themes=_statements(merged.themes, MAX_THEMES, STATEMENT_MAX),
        principles=_statements(merged.principles, MAX_PRINCIPLES, STATEMENT_MAX),
        skills=_statements(merged.skills, MAX_SKILLS, SKILL_MAX),
        not_looking_for=not_looking_for,
        working_style=_working_style(merged.working_style),
        recognition=_recognition(merged),
        strengths=strengths,
        roles=roles,
    )
    return document, warnings


def stories_of(document: CareerArcDocument) -> list[CareerArcStory]:
    return [story for role in document.roles for story in role.stories]


def _strengths(
    merged: CareerArcExtraction, roles: list[CareerArcRole]
) -> tuple[list[CareerArcStrength], int]:
    """A suggested strength is kept only if at least one story it names
    exists, since a strength without proof is just a tag."""
    story_ids: dict[str, uuid.UUID] = {}
    for role in roles:
        for story in role.stories:
            story_ids.setdefault(_key(story.title), story.id)

    strengths: list[CareerArcStrength] = []
    for suggestion in merged.strengths:
        evidence = list(
            dict.fromkeys(
                story_ids[_key(title)]
                for title in suggestion.evidence_titles
                if _key(title) in story_ids
            )
        )[:MAX_EVIDENCE]
        skill, _ = _clip(suggestion.skill, STRENGTH_SKILL_MAX)
        if not evidence or not skill or len(strengths) >= MAX_STRENGTHS:
            continue
        how_it_shows, _ = _clip(suggestion.how_it_shows, HOW_IT_SHOWS_MAX)
        strengths.append(
            CareerArcStrength(
                id=uuid.uuid4(),
                skill=skill,
                how_it_shows=how_it_shows,
                evidence=evidence,
                source="suggested",
            )
        )
    return strengths, len(merged.strengths) - len(strengths)


def _recognition(merged: CareerArcExtraction) -> list[CareerArcRecognition]:
    items = []
    for item in merged.recognition[:MAX_RECOGNITION]:
        title, _ = _clip(item.title, RECOGNITION_FIELD_MAX)
        if not title:
            continue
        items.append(
            CareerArcRecognition(
                id=uuid.uuid4(),
                title=title,
                issuer=_clip(item.issuer, RECOGNITION_FIELD_MAX)[0],
                year=_clip(item.year, RECOGNITION_FIELD_MAX)[0],
                link=_clip(item.link, RECOGNITION_FIELD_MAX)[0],
                kind=item.kind,
            )
        )
    return items


def _working_style(style: WorkingStyle) -> WorkingStyle:
    return WorkingStyle(
        **{key: _clip(getattr(style, key), WORKING_STYLE_MAX)[0] for key in WORKING_STYLE_KEYS}
    )


def _key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", title.lower())


def _role_fields(content: RoleContent) -> tuple[dict[str, Any], list[str]]:
    fields: dict[str, Any] = {
        "kind": content.kind,
        "is_current": content.is_current,
        "status": content.status,
        "ownership": content.ownership,
        "team_size": (
            content.team_size
            if content.team_size is not None and 0 <= content.team_size <= MAX_TEAM_SIZE
            else None
        ),
    }
    trimmed = []
    for name in ROLE_SHORT_FIELDS:
        fields[name], cut = _clip(getattr(content, name), SHORT_FIELD_MAX)
        if cut:
            trimmed.append(name)
    fields["overview"], cut = _clip(content.overview, OVERVIEW_MAX)
    if cut:
        trimmed.append("overview")
    fields["stack"] = _statements(content.stack, MAX_STACK, SKILL_MAX)
    for name in ROLE_DETAIL_FIELDS:
        fields[name], cut = _clip(getattr(content, name), DETAIL_MAX)
        if cut:
            trimmed.append(name)
    links = [link.strip() for link in content.links if link.strip()]
    fields["links"] = [link for link in links if len(link) <= LINK_MAX][:MAX_LINKS]
    if len(fields["links"]) < len(links):
        trimmed.append("links")
    return fields, trimmed


def _story_fields(story: StoryContent) -> tuple[dict[str, Any], list[str]]:
    limits = {"title": TITLE_MAX, **dict.fromkeys(STORY_TEXT_FIELDS, LONG_FIELD_MAX)}
    fields: dict[str, Any] = {}
    trimmed = []
    for name, limit in limits.items():
        fields[name], cut = _clip(getattr(story, name), limit)
        if cut:
            trimmed.append(name)

    skills = [skill.strip() for skill in story.skills if skill.strip()]
    fields["skills"] = [skill[:SKILL_MAX] for skill in skills][:MAX_STORY_SKILLS]
    if len(skills) > MAX_STORY_SKILLS or any(len(skill) > SKILL_MAX for skill in skills):
        trimmed.append("skills")

    links = [link.strip() for link in story.links if link.strip()]
    fields["links"] = [link for link in links if len(link) <= LINK_MAX][:MAX_LINKS]
    if len(fields["links"]) < len(links):
        trimmed.append("links")
    return fields, trimmed


def _clip(value: str | None, limit: int) -> tuple[str | None, bool]:
    cleaned = (value or "").strip()
    if not cleaned:
        return None, False
    return cleaned[:limit], len(cleaned) > limit


def _statements(values: list[str], max_items: int, max_chars: int) -> list[str]:
    cleaned = [value.strip()[:max_chars] for value in values if value.strip()]
    return cleaned[:max_items]
